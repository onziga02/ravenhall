"""The dashboard. Every page needs a login, and every change must come from the dashboard itself."""
import hmac
import re
import time
from datetime import date
from zoneinfo import available_timezones
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from .. import pipeline
from ..autopilot import pilot, poster, rewards
from ..core import config, db, jobs
from ..media import downloads, moments, transcribe, vault
from ..rules import google
from ..rules.ai import spent_today
from ..sources import link
from ..money import books
from ..publishing import desk
from ..studio import clips, post, trial

if len(config.DASHBOARD_PASSWORD) < 10 or len(config.SECRET_KEY) < 32:
    raise RuntimeError("Set DASHBOARD_PASSWORD (10+ characters) and SECRET_KEY (32+ characters) before starting.")


@asynccontextmanager
async def lifespan(_):
    db.init()
    yield
    db.close()


app = FastAPI(title="RAVENHALL", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
T = Jinja2Templates(Path(__file__).parent / "templates")
T.env.globals["STATES"] = pipeline.STATES
T.env.filters["usd"] = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.2f}"
T.env.globals["KINDS"] = books.KINDS
T.env.globals["KSTATES"] = clips.STATES
T.env.globals["DSTATES"] = downloads.STATES
T.env.globals["FSTATES"] = vault.STATES
T.env.filters["clock"] = lambda s: f"{int(s) // 3600}:{int(s) % 3600 // 60:02}:{int(s) % 60:02}" if s >= 3600 else f"{int(s) // 60}:{int(s) % 60:02}"
T.env.filters["gb"] = lambda n: f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(n / 1e6, 0.1):.1f} MB"
T.env.filters["safe_url"] = lambda u: u if u and urlsplit(u).scheme in ("http", "https") else None
fails: list[float] = []


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path.startswith("/link/"):  # the browser add-on, which has its own key
        if not hmac.compare_digest(request.headers.get("x-ravenhall-key", "").encode(), config.LINK_KEY.encode()):
            return HTMLResponse("Wrong key.", 403)
        return await call_next(request)
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if urlsplit(origin).netloc != request.headers.get("host"):
            return HTMLResponse("This request did not come from the dashboard.", 403)
    if request.url.path not in ("/login", "/alive", "/connect/callback") and not request.session.get("ok"):
        return RedirectResponse("/login", 303)
    r = await call_next(request)
    r.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                      "Cache-Control": "no-store",
                      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; media-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'"})
    return r


# added after the guard, so the session is ready when the guard runs
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, same_site="strict", https_only=config.COOKIE_SECURE, max_age=14 * 86400)


def show(request, name, **ctx):
    with db.tx() as c:
        cfg = db.settings(c)
        ctx["paused"], ctx["zone"] = cfg["paused"], cfg["timezone"]
    return T.TemplateResponse(request, name, {**ctx, "msg": request.query_params.get("msg"), "page": name})


def back(path, msg=None):
    return RedirectResponse(path + (f"?msg={quote(msg)}" if msg else ""), 303)


@app.get("/alive")
def alive():
    with db.tx() as c:
        c.execute("SELECT 1")
    return {"ok": True}


class LinkPage(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f-]{27}$")
    status: int
    html: str = Field(max_length=5_000_000)


@app.get("/link/todo")
def link_todo(request: Request):
    with db.tx() as c:
        db.note(c, "link_version", re.sub(r"[^\d.]", "", request.headers.get("x-ravenhall-version", ""))[:20])
    return {"ids": link.todo()}


@app.get("/link/reminders")
def link_reminders():
    return desk.reminders()


@app.post("/link/page")
def link_page(p: LinkPage):
    return {"stop": link.page(p.id, p.status, p.html)}


@app.get("/link/join")
def link_join():
    return {"id": pilot.to_join()}


class Joined(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f-]{27}$")
    ok: bool
    note: str = Field("", max_length=1000)


@app.post("/link/joined")
def link_joined(j: Joined):
    pilot.join_result(j.id, j.ok, j.note)
    return {"ok": True}


@app.get("/login")
def login_page(request: Request):
    return T.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
def login(request: Request, password: str = Form("")):
    now = time.monotonic()
    fails[:] = [t for t in fails if now - t < 300]
    if len(fails) >= 8:
        return T.TemplateResponse(request, "login.html", {"error": "Too many tries. Wait five minutes."}, status_code=429)
    if not hmac.compare_digest(password.encode(), config.DASHBOARD_PASSWORD.encode()):
        fails.append(now)
        return T.TemplateResponse(request, "login.html", {"error": "Wrong password."}, status_code=401)
    request.session["ok"] = True
    return back("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return back("/login")


REVIEW = ("SELECT f.*, c.title, count(m.id) n, count(*) FILTER(WHERE m.state='suggested') todo, count(*) FILTER(WHERE m.state='approved') yes, "
          "count(*) FILTER(WHERE m.state='rejected') no FROM footage f JOIN campaigns c ON c.id=f.campaign_id LEFT JOIN moments m ON m.footage_id=f.id GROUP BY f.id,c.title ")


@app.get("/")
def today(request: Request):
    with db.tx() as c:
        ask = c.execute("SELECT r.id,r.label,r.question,r.quote,c.id cid,c.title,c.score FROM campaigns c "
                        "JOIN rules r ON r.brief_id=(SELECT max(id) FROM briefs WHERE campaign_id=c.id) "
                        "WHERE r.blocking AND (c.state='joined' OR c.state='needs_answer' AND r.before='join') "
                        "ORDER BY c.state='joined' DESC, c.score DESC, c.id, r.id LIMIT 30").fetchall()
        join = c.execute("SELECT * FROM campaigns WHERE state='waiting' ORDER BY score DESC LIMIT 20").fetchall()
        counts = {r["state"]: r["n"] for r in c.execute("SELECT state,count(*) n FROM campaigns GROUP BY state")}
        review = c.execute(REVIEW + "HAVING count(*) FILTER(WHERE m.state='suggested')>0 ORDER BY f.id DESC LIMIT 20").fetchall()
        post_desk, stale = desk.board(c), books.stale(c)
        made = c.execute(clips.ONE + "WHERE k.state IN ('passed','yours','questions','blocked','failed') ORDER BY k.state='passed' DESC, k.state='yours' DESC, k.id DESC LIMIT 20").fetchall()
    return show(request, "today.html", stale=stale, desk=post_desk, made=made, review=review, ask=ask, join=join, counts=counts)


@app.get("/campaigns")
def campaigns(request: Request, state: str = ""):
    with db.tx() as c:
        rows = c.execute("SELECT * FROM campaigns WHERE %s='' OR state=%s ORDER BY (state IN ('skipped','declined')), score DESC NULLS LAST, id DESC LIMIT 300",
                         (state, state)).fetchall()
    return show(request, "campaigns.html", rows=rows, state=state)


@app.get("/campaigns/{cid}")
def campaign(request: Request, cid: int):
    with db.tx() as c:
        row = c.execute("SELECT * FROM campaigns WHERE id=%s", (cid,)).fetchone()
        if not row:
            raise HTTPException(404)
        brief = c.execute("SELECT * FROM briefs WHERE campaign_id=%s ORDER BY version DESC LIMIT 1", (cid,)).fetchone()
        rules = pipeline.current_rules(c, cid)
        history = c.execute("SELECT * FROM history WHERE campaign_id=%s ORDER BY id DESC LIMIT 50", (cid,)).fetchall()
        src = c.execute("SELECT name FROM sources WHERE key=%s", (row["source_key"],)).fetchone()
        videos = c.execute("SELECT * FROM footage WHERE campaign_id=%s ORDER BY id", (cid,)).fetchall()
        gets = c.execute("SELECT * FROM downloads WHERE campaign_id=%s AND state<>'done' ORDER BY id", (cid,)).fetchall()
    return show(request, "campaign.html", videos=videos, gets=gets, inbox=vault.inbox() if row["state"] == "joined" else [], c=row, brief=brief, rules=rules, history=history, source=src["name"] if src else "Pasted by you")


@app.post("/campaigns/{cid}/rules")
def private_rules(cid: int, body: str = Form("")):
    body = body.strip()
    if not 10 <= len(body) <= 60000:
        return back(f"/campaigns/{cid}", "Paste the rules first.")
    return back(f"/campaigns/{cid}", pipeline.add_private_rules(cid, body) or "Saved. The rules are being read again.")


@app.post("/campaigns/{cid}/footage")
def add_footage(cid: int, permission: str = Form(""), inbox: str = Form(""), video: UploadFile | None = File(None)):
    upload = (video.filename, video.file, video.size or 0) if video and video.filename else None
    fid, err = vault.add(cid, permission, inbox or None, upload)
    return back(f"/campaigns/{cid}", err) if err else back(f"/footage/{fid}")


@app.post("/downloads/{did}/retry")
def retry_download(did: int):
    with db.tx() as c:
        d = c.execute("SELECT * FROM downloads WHERE id=%s", (did,)).fetchone()
        if not d:
            raise HTTPException(404)
        if d["state"] == "failed":
            downloads.start(c, did)
    return back(f"/campaigns/{d['campaign_id']}")


@app.get("/footage")
def footage_list(request: Request):
    with db.tx() as c:
        rows = c.execute(REVIEW + "ORDER BY f.id DESC").fetchall()
    yes, no = sum(r["yes"] for r in rows), sum(r["no"] for r in rows)
    return show(request, "footage_list.html", rows=rows, rate=round(100 * yes / (yes + no)) if yes + no else None, decided=yes + no)


@app.get("/footage/{fid}")
def footage(request: Request, fid: int):
    with db.tx() as c:
        f = c.execute("SELECT f.*, c.title, c.facts FROM footage f JOIN campaigns c ON c.id=f.campaign_id WHERE f.id=%s", (fid,)).fetchone()
        if not f:
            raise HTTPException(404)
        rows = c.execute("SELECT m.*, k.id clip, k.state kstate FROM moments m LEFT JOIN clips k ON k.moment_id=m.id WHERE footage_id=%s ORDER BY (m.state='rejected'), m.score DESC, start_s", (fid,)).fetchall()
    busy = f["state"] in ("checking", "listening", "finding") or any(not m["preview"] for m in rows)
    return show(request, "footage.html", f=f, moments=rows, busy=busy, limits=moments.limits(f["facts"]))


@app.post("/footage/{fid}/{action}")
def footage_act(fid: int, action: str):
    if action == "remove":
        cid = vault.remove(fid)
        if cid is False:
            return back(f"/footage/{fid}", "This video has posted clips, so it stays on record.")
        return back(f"/campaigns/{cid}" if cid else "/footage", "Removed.")
    with db.tx() as c:
        f = vault.get(c, fid)
        if not f or action not in ("retry", "find"):
            raise HTTPException(404)
        if action == "retry" and f["state"] == "failed":
            vault.start(c, fid)
        elif action == "find" and f["state"] == "ready":
            transcribe.queue_find(c, fid)
    return back(f"/footage/{fid}")


@app.post("/moments/{mid}/{action}")
def moment_act(mid: int, action: str):
    states = {"approve": "approved", "reject": "rejected", "undo": "suggested"}
    if action not in states:
        raise HTTPException(404)
    fid, err = moments.decide(mid, states[action])
    return RedirectResponse(f"/footage/{fid}#m{mid}", 303) if fid else back("/footage", err)


@app.get("/moments/{mid}/video")
def moment_video(mid: int):
    p = vault.preview_path(mid)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="video/mp4")


def free_use(c):
    return {k: (google.used_today(c, m), google.LIMITS[m][1]) for k, m in (("light", config.GOOGLE_LIGHT), ("strong", config.GOOGLE_STRONG))}


def try_ai(c):
    """Tests the checker, then checks the clips that are waiting for you."""
    c.execute("DELETE FROM settings WHERE key='ai_trial'")
    jobs.enqueue(c, "try_ai", dedupe="try_ai", lane="media")
    for k in c.execute("SELECT id FROM clips WHERE state='yours' ORDER BY id DESC LIMIT 5").fetchall():
        jobs.enqueue(c, "check_clip", {"clip_id": k["id"]}, dedupe=f"check-clip:{k['id']}", lane="media")


@app.get("/autopilot")
def autopilot(request: Request):
    with db.tx() as c:
        keep = pilot.linked(c)
        ctx = dict(cfg=db.settings(c), brake=pilot.brake(c), ready=pilot.ready(c), connected=pilot.connected(c), ai=config.ai_key(c)[0], free=free_use(c), trial=trial.result(c), rewards=rewards.connected(c),
                   key=bool(db.secret(c, "UPLOAD_POST_KEY")), linked=keep["linked"],
                   addon=pilot.addon_ok(c),
                   stuck=c.execute(desk.ALL + "WHERE p.auto_error IS NOT NULL AND p.state IN ('queued','sending','posted') ORDER BY p.id").fetchall(),
                   did=c.execute("SELECT h.*, c.title FROM history h LEFT JOIN campaigns c ON c.id=h.campaign_id WHERE actor IN ('Autopilot','Content Rewards') ORDER BY h.id DESC LIMIT 30").fetchall())
    return show(request, "autopilot.html", **ctx)


@app.post("/autopilot/{action}")
def autopilot_do(action: str, name: str = Form(""), key: str = Form(""), joins_per_day: int = Form(2), max_joined: int = Form(5), join_score: int = Form(60), max_waiting: int = Form(10)):
    msg = "Saved."
    if action in ("on", "off"):
        with db.tx() as c:
            if action == "on" and not pilot.connected(c):
                return back("/autopilot", "Finish steps 1 to 3 first.")
        pilot.switch(action == "on")
        msg = f"Autopilot is {action}."
    elif action == "key" and name in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "UPLOAD_POST_KEY"):
        key = key.strip()
        if not re.fullmatch(r"[\x21-\x7e]{20,1000}", key) or (name == "ANTHROPIC_API_KEY") != key.startswith("sk-ant-"):
            return back("/autopilot", "That doesn't look like the right key. Copy it again.")
        if name == "GEMINI_API_KEY" and (bad := google.test_key(key)):
            return back("/autopilot", bad)
        with db.tx() as c:
            db.set_secret(c, name, key)
            db.log(c, "You", "Saved the " + {"GEMINI_API_KEY": "Google", "ANTHROPIC_API_KEY": "Claude"}.get(name, "Upload-Post") + " key")
            if name == "ANTHROPIC_API_KEY":
                db.drop_secret(c, "GEMINI_API_KEY")  # the last one you saved is the one it uses
            if name != "UPLOAD_POST_KEY":  # what was done without AI is done again
                try_ai(c)
                for b in c.execute("SELECT b.id FROM briefs b JOIN campaigns c ON c.id=b.campaign_id WHERE b.id=(SELECT max(id) FROM briefs WHERE campaign_id=c.id) "
                                   "AND c.state IN ('waiting','needs_answer','joined') AND b.read_by='code only' ORDER BY (c.state='joined') DESC, c.score DESC NULLS LAST").fetchall():
                    jobs.enqueue(c, "read_brief", {"brief_id": b["id"]}, dedupe=f"read:{b['id']}")
    elif action == "limits":
        if not (0 <= joins_per_day <= 10 and 1 <= max_joined <= 30 and 35 <= join_score <= 100 and 1 <= max_waiting <= 50):
            return back("/autopilot", "Use sensible numbers.")
        with db.tx() as c:
            for k, v in dict(joins_per_day=joins_per_day, max_joined=max_joined, join_score=join_score, max_waiting=max_waiting).items():
                db.set_setting(c, k, v)
    elif action == "try":
        with db.tx() as c:
            try_ai(c)
        msg = "Testing now. The result shows here in a few minutes."
    elif action == "disconnect":
        rewards.forget()
    elif action != "check":
        raise HTTPException(404)
    if action == "check" or name == "UPLOAD_POST_KEY":
        try:
            msg = poster.accounts() or "Your accounts are linked."
        except Exception:
            msg = "Upload-Post didn't answer. Try again in a few minutes."
    return back("/autopilot", msg)


@app.get("/connect/start")
def connect_start():
    try:
        return RedirectResponse(rewards.start(), 303)
    except Exception as e:
        return back("/autopilot", str(e) if isinstance(e, jobs.GiveUp) else "Content Rewards didn't answer. Try again in a few minutes.")


@app.get("/connect/callback")
def connect_back(request: Request, code: str = "", state: str = ""):
    """Content Rewards sends you back here. The dashboard's own sign-in isn't visible on this hop, so a one-time code is checked instead."""
    try:
        err = rewards.finish(code, state)
    except Exception:
        err = "Content Rewards didn't answer. Try again."
    return T.TemplateResponse(request, "connected.html", {"error": err})


@app.get("/money")
def money(request: Request):
    with db.tx() as c:
        b = books.books(c)
        camps = c.execute("SELECT id,title FROM campaigns WHERE state IN ('joined','paused') OR id IN (SELECT campaign_id FROM money) ORDER BY title").fetchall()
    return show(request, "money.html", b=b, camps=camps, today=date.today())


@app.get("/money.csv")
def money_csv():
    with db.tx() as c:
        text = books.sheet(c)
    return Response("\ufeff" + text, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=ravenhall-money.csv"})


@app.post("/money/views")
async def money_views(request: Request):
    form = {int(k[2:]): str(v) for k, v in (await request.form()).items() if k.startswith("v-") and k[2:].isdigit()}
    saved, err = await run_in_threadpool(books.set_many, form)
    return back("/money", err or f"Saved views for {saved} post{'' if saved == 1 else 's'}.")


@app.post("/money/add")
def money_add(kind: str = Form(""), amount: str = Form(""), campaign: str = Form(""), post: str = Form(""), on: str = Form(""), note: str = Form("")):
    try:
        day = date.fromisoformat(on) if on else None
    except ValueError:
        day = date.min
    to = f"/posts/{int(post)}" if post.isdigit() else "/money"
    return back(to, books.record(kind, amount, int(campaign) if campaign.isdigit() else None, int(post) if post.isdigit() else None, day, note) or "Saved.")


@app.post("/money/total")
def money_total(total: str = Form("")):
    return back("/money", books.says(total) or "Compared with your records below.")


@app.post("/money/{mid}/remove")
def money_remove(mid: int):
    books.remove(mid)
    return back("/money", "Removed.")


@app.get("/app.js")
def script():
    return FileResponse(Path(__file__).parent / "app.js", media_type="text/javascript")


@app.post("/timezone")
def set_zone(zone: str = Form("")):
    if zone not in available_timezones():
        raise HTTPException(400)
    with db.tx() as c:
        db.set_setting(c, "timezone", zone)
        desk.replan(c)
    return {"ok": True}


@app.get("/queue")
def queue(request: Request):
    with db.tx() as c:
        rows = desk.board(c)
    return show(request, "queue.html", desk=rows)


@app.get("/posts/{pid}")
def post_page(request: Request, pid: int):
    with db.tx() as c:
        p = desk.get(c, pid)
        if not p:
            raise HTTPException(404)
        desk.refresh(c, p)
        lines = c.execute("SELECT * FROM money WHERE post_id=%s ORDER BY id", (pid,)).fetchall()
    return show(request, "post.html", p=p, worth=books.estimate(p["terms"], p["views"]), lines=lines, today=date.today(), place=desk.PLACES[p["platform"]])


@app.post("/posts/{pid}/release")
def post_release(pid: int):
    return back(f"/posts/{pid}", desk.release(pid) or "The autopilot will try again.")


@app.post("/posts/{pid}/review")
def post_review(pid: int, result: str = Form(""), why: str = Form("")):
    return back(f"/posts/{pid}", books.review(pid, result, why) or "Saved.")


@app.post("/posts/{pid}/{action}")
def post_act(pid: int, action: str, url: str = Form(""), minutes_ago: int = Form(0)):
    do = {"posted": lambda: desk.posted(pid, url, minutes_ago), "link": lambda: desk.set_link(pid, url), "submitted": lambda: desk.submitted(pid, url),
          "undo": lambda: desk.undo(pid), "skip": lambda: desk.skip(pid)}.get(action)
    if not do:
        raise HTTPException(404)
    err = do()
    return back("/queue" if action in ("submitted", "skip") and not err else f"/posts/{pid}", err or ("Submitted. Well done." if action == "submitted" else None))


@app.get("/clips")
def clip_list(request: Request):
    with db.tx() as c:
        rows = c.execute(clips.ONE + "ORDER BY (k.state='rejected'), k.id DESC LIMIT 200").fetchall()
    return show(request, "clips.html", rows=rows, busy=any(r["state"] in ("making", "checking") for r in rows))


@app.get("/clips/{kid}")
def clip_page(request: Request, kid: int):
    with db.tx() as c:
        k = clips.get(c, kid)
        if not k:
            raise HTTPException(404)
        on = clips.platforms(c, k["facts"])
    return show(request, "clip.html", k=k, captions={p: post.final(k["caption"], k["facts"], p) for p in on} if k["caption"] else {},
                ready=clips.path_of(kid).is_file() and k["state"] not in ("making", "failed"), busy=k["state"] in ("making", "checking"))


@app.get("/clips/{kid}/video")
def clip_video(kid: int, download: bool = False):
    p = clips.path_of(kid)
    with db.tx() as c:
        k = clips.get(c, kid)
    if not k or not p.is_file():
        raise HTTPException(404)
    if download and k["state"] != "approved":
        return back(f"/clips/{kid}", "Approve the clip first.")
    return FileResponse(p, media_type="video/mp4", filename=f"ravenhall-clip-{kid}.mp4" if download else None)


@app.post("/clips/{kid}/edit")
def clip_edit(kid: int, hook: str = Form(""), caption: str = Form(""), layout: str = Form("fit"), show_words: bool = Form(False), ad_on_screen: bool = Form(False),
              trim_start: float = Form(0), trim_end: float = Form(0), fixes: str = Form("")):
    return back(f"/clips/{kid}", clips.edit(kid, hook, caption, layout, show_words, ad_on_screen, trim_start, trim_end, fixes) or "Saved. The clip is being made again.")


@app.post("/clips/{kid}/{action}")
def clip_act(kid: int, action: str):
    err = clips.decide(kid, action)
    return back(f"/clips/{kid}", err or ("Approved, and added to the posting queue." if action == "approve" else None))


@app.post("/campaigns/{cid}/{action}")
def act(cid: int, action: str):
    return back(f"/campaigns/{cid}", pipeline.decide(cid, action))


@app.post("/rules/{rid}")
def answer(rid: int, answer: str = Form(""), to: str = Form("")):
    err = pipeline.answer_rule(rid, answer)
    return back(f"/campaigns/{int(to)}" if to.isdigit() else "/", err or "Saved.")


@app.get("/add")
def add_page(request: Request):
    with db.tx() as c:
        src = c.execute("SELECT key,name FROM sources ORDER BY name").fetchall()
    return show(request, "add.html", sources=src)


@app.post("/add")
def add(title: str = Form(""), body: str = Form(""), url: str = Form(""), source: str = Form("pasted")):
    title, body, url = title.strip(), body.strip(), url.strip()
    if not title or len(body) < 40:
        return back("/add", "Give it a name and paste the full brief.")
    if len(body) > 60000:
        return back("/add", "That brief is too long. Paste only the campaign's rules.")
    if url and urlsplit(url).scheme not in ("http", "https"):
        return back("/add", "The link must start with https://")
    with db.tx() as c:
        if source != "pasted" and not c.execute("SELECT 1 FROM sources WHERE key=%s", (source,)).fetchone():
            source = "pasted"
    return back(f"/campaigns/{pipeline.paste_brief(title, body, url or None, source)}", "Added. Its rules are being read now.")


@app.get("/health")
def health(request: Request):
    with db.tx() as c:
        ctx = dict(sources=c.execute("SELECT * FROM sources ORDER BY name").fetchall(), cfg=db.settings(c),
                   failed=c.execute("SELECT * FROM jobs WHERE state='failed' ORDER BY id DESC LIMIT 20").fetchall(),
                   queue=c.execute("SELECT count(*) FILTER(WHERE state='queued') queued, count(*) FILTER(WHERE state='running') running, "
                                   "count(*) FILTER(WHERE state='done' AND finished_at>now()-interval '1 day') done FROM jobs").fetchone(),
                   link=c.execute("SELECT (value#>>'{}')::timestamptz at, (value#>>'{}')::timestamptz > now()-interval '40 minutes' ok, "
                                  "(SELECT value#>>'{}' FROM settings WHERE key='link_state') state FROM settings WHERE key='link_seen'").fetchone(),
                   spent=spent_today(c), ai=config.ai_key(c)[0], free=free_use(c),
                   worker=c.execute("SELECT (value#>>'{}')::timestamptz > now()-interval '3 minutes' ok FROM settings WHERE key='main_seen'").fetchone(),
                   media=c.execute("SELECT (value#>>'{}')::timestamptz > now()-interval '3 minutes' OR EXISTS(SELECT 1 FROM jobs WHERE lane='media' AND state='running' AND locked_at>now()-interval '3 minutes') ok FROM settings WHERE key='media_seen'").fetchone(),
                   history=c.execute("SELECT h.*,c.title FROM history h LEFT JOIN campaigns c ON c.id=h.campaign_id ORDER BY h.id DESC LIMIT 40").fetchall())
    return show(request, "health.html", **ctx)


@app.post("/pause")
def pause():
    with db.tx() as c:
        new = not db.settings(c)["paused"]
        db.set_setting(c, "paused", new)
        db.log(c, "You", "Stopped everything" if new else "Started everything again")
    return back("/health")


@app.post("/sources/{key}/{action}")
def source(key: str, action: str):
    if action not in ("on", "off", "scan"):
        raise HTTPException(404)
    with db.tx() as c:
        s = c.execute("SELECT * FROM sources WHERE key=%s", (key,)).fetchone()
        if not s:
            raise HTTPException(404)
        if not s["can_scan"]:
            return back("/health", s["note"])
        if action == "scan":
            if not s["enabled"]:
                return back("/health", "Turn the source on first.")
            jobs.enqueue(c, "scan_source", {"key": key}, dedupe=f"scan:{key}")
            return back("/health", "Scan queued.")
        c.execute("UPDATE sources SET enabled=%s WHERE key=%s", (action == "on", key))
        db.log(c, "You", f"Turned {s['name']} {action}")
    return back("/health")


@app.post("/jobs/{jid}/retry")
def retry(jid: int):
    with db.tx() as c:
        j = c.execute("DELETE FROM jobs WHERE id=%s AND state='failed' RETURNING *", (jid,)).fetchone()
        if j:
            jobs.enqueue(c, j["kind"], j["payload"], j["dedupe"], lane=j["lane"])
    return back("/health", "Queued again.")


@app.post("/settings")
def save_settings(platforms: list[str] = Form([]), expected_views: int = Form(...), ai_daily_limit_usd: float = Form(...),
                  allow_gambling: bool = Form(False), auto_clips: int = Form(3),
                  posts_per_day: int = Form(3), post_gap_hours: int = Form(3), post_from: int = Form(10), post_to: int = Form(22)):
    good = [p for p in ("TikTok", "Instagram", "YouTube", "Facebook", "X") if p in platforms]
    if not good or not 100 <= expected_views <= 10_000_000 or not 0 <= ai_daily_limit_usd <= 1000 or not 0 <= auto_clips <= 10 \
            or not 1 <= posts_per_day <= 20 or not 0 <= post_gap_hours <= 24 or not 0 <= post_from < post_to <= 24:
        return back("/health", "Check the settings: pick a platform and use sensible numbers.")
    with db.tx() as c:
        for k, v in dict(platforms=good, expected_views=expected_views, ai_daily_limit_usd=ai_daily_limit_usd, allow_gambling=allow_gambling, auto_clips=auto_clips,
                         posts_per_day=posts_per_day, post_gap_hours=post_gap_hours, post_from=post_from, post_to=post_to).items():
            db.set_setting(c, k, v)
        db.log(c, "You", "Changed the settings")
        for r in c.execute("SELECT id FROM campaigns WHERE facts<>'{}' ORDER BY id").fetchall():
            pipeline.rejudge(c, r["id"])
        desk.replan(c)
    return back("/health", "Saved. Every campaign was scored again.")
