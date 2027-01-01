"""The dashboard. Every page needs a login, and every change must come from the dashboard itself."""
import hmac
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .. import pipeline
from ..core import config, db, jobs
from ..rules.ai import spent_today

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
T.env.filters["safe_url"] = lambda u: u if u and urlsplit(u).scheme in ("http", "https") else None
fails: list[float] = []


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if urlsplit(origin).netloc != request.headers.get("host"):
            return HTMLResponse("This request did not come from the dashboard.", 403)
    if request.url.path not in ("/login", "/alive") and not request.session.get("ok"):
        return RedirectResponse("/login", 303)
    r = await call_next(request)
    r.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                      "Cache-Control": "no-store",
                      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"})
    return r


# added after the guard, so the session is ready when the guard runs
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, same_site="strict", https_only=config.COOKIE_SECURE, max_age=14 * 86400)


def show(request, name, **ctx):
    with db.tx() as c:
        ctx["paused"] = db.settings(c)["paused"]
    return T.TemplateResponse(request, name, {**ctx, "msg": request.query_params.get("msg"), "page": name})


def back(path, msg=None):
    return RedirectResponse(path + (f"?msg={quote(msg)}" if msg else ""), 303)


@app.get("/alive")
def alive():
    with db.tx() as c:
        c.execute("SELECT 1")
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


@app.get("/")
def today(request: Request):
    with db.tx() as c:
        ask = c.execute("SELECT r.id,r.label,r.question,r.quote,c.id cid,c.title,c.score FROM campaigns c "
                        "JOIN rules r ON r.brief_id=(SELECT max(id) FROM briefs WHERE campaign_id=c.id) "
                        "WHERE r.blocking AND (c.state='joined' OR c.state='needs_answer' AND r.before='join') "
                        "ORDER BY c.state='joined' DESC, c.score DESC, c.id, r.id LIMIT 30").fetchall()
        join = c.execute("SELECT * FROM campaigns WHERE state='waiting' ORDER BY score DESC LIMIT 20").fetchall()
        counts = {r["state"]: r["n"] for r in c.execute("SELECT state,count(*) n FROM campaigns GROUP BY state")}
    return show(request, "today.html", ask=ask, join=join, counts=counts)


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
    return show(request, "campaign.html", c=row, brief=brief, rules=rules, history=history, source=src["name"] if src else "Pasted by you")


@app.post("/campaigns/{cid}/rules")
def private_rules(cid: int, body: str = Form("")):
    body = body.strip()
    if not 10 <= len(body) <= 60000:
        return back(f"/campaigns/{cid}", "Paste the rules first.")
    return back(f"/campaigns/{cid}", pipeline.add_private_rules(cid, body) or "Saved. The rules are being read again.")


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
                   spent=spent_today(c), ai=config.ai_available(),
                   worker=c.execute("SELECT (value#>>'{}')::timestamptz > now()-interval '3 minutes' ok FROM settings WHERE key='worker_seen'").fetchone(),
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
            jobs.enqueue(c, j["kind"], j["payload"], j["dedupe"])
    return back("/health", "Queued again.")


@app.post("/settings")
def save_settings(platforms: list[str] = Form([]), expected_views: int = Form(...), ai_daily_limit_usd: float = Form(...),
                  allow_gambling: bool = Form(False)):
    good = [p for p in ("TikTok", "Instagram", "YouTube", "Facebook", "X") if p in platforms]
    if not good or not 100 <= expected_views <= 10_000_000 or not 0 <= ai_daily_limit_usd <= 1000:
        return back("/health", "Check the settings: pick a platform and use sensible numbers.")
    with db.tx() as c:
        for k, v in dict(platforms=good, expected_views=expected_views, ai_daily_limit_usd=ai_daily_limit_usd, allow_gambling=allow_gambling).items():
            db.set_setting(c, k, v)
        db.log(c, "You", "Changed the settings")
        for r in c.execute("SELECT id FROM campaigns WHERE facts<>'{}' ORDER BY id").fetchall():
            pipeline.rejudge(c, r["id"])
    return back("/health", "Saved. Every campaign was scored again.")
