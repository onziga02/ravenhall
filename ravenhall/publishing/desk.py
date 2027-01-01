"""The publish desk: plans when to post each approved clip, and counts down to each campaign's submission deadline.

You post and submit. RAVENHALL prepares, reminds and keeps the record."""
import re
from datetime import datetime, time, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from ..core import db, jobs
from ..money import books
from ..studio import post

PLACES = {
    "TikTok": ("https://www.tiktok.com/tiktokstudio/upload", "Click Show more, turn on “Disclose commercial content”, and choose “Branded content”."),
    "Instagram": ("https://www.instagram.com/", "Use the Instagram app on your phone, because the website can't add the ad label. Send the video to your phone first. Under More options, add the paid partnership label. It needs a professional account."),
    "YouTube": ("https://www.youtube.com/upload", "Under Paid promotion, say that the video includes branded content. A vertical video this short becomes a Short."),
    "Facebook": ("https://www.facebook.com/reels/create", "Turn on the paid partnership label if your page offers it."),
    "X": ("https://x.com/compose/post", "Keep #ad in the post, because that is your ad label there."),
}
LINKS = {
    "TikTok": (r"(www\.|m\.)?tiktok\.com", r"/@[\w.-]+/video/\d+", r"(vm|vt)\.tiktok\.com", r"/\w+"),
    "Instagram": (r"(www\.)?instagram\.com", r"/([\w.]+/)?(reels?|p)/[\w-]+"),
    "YouTube": (r"(www\.|m\.)?youtube\.com", r"/(shorts/[\w-]{6,}|watch)", r"youtu\.be", r"/[\w-]{6,}"),
    "Facebook": (r"(www\.|m\.|web\.)?facebook\.com", r"/(reel/\d+|share/[rv]/\w+|watch/?|[\w.]+/videos/[\w./-]*\d+)", r"fb\.watch", r"/[\w-]+"),
    "X": (r"(www\.)?(x|twitter)\.com", r"/\w+/status/\d+"),
}
ALL = ("SELECT p.*, k.caption, k.version, k.seconds, k.state kstate, m.title, c.id cid, c.title campaign, c.url curl, c.source_key, c.state cstate, c.no_post, c.facts, c.updated_at checked, "
       "(c.state='joined' AND NOT c.no_post AND k.state='approved') AS live FROM posts p JOIN clips k ON k.id=p.clip_id JOIN moments m ON m.id=k.moment_id "
       "JOIN footage f ON f.id=m.footage_id JOIN campaigns c ON c.id=f.campaign_id ")


def now():
    return datetime.now(timezone.utc)


def clean_link(platform, url):
    """The post's own address without tracking, or None when it isn't a link to a post on that platform."""
    p = urlsplit(url.strip() if "://" in url else "https://" + url.strip())
    rules = LINKS[platform]
    for host, path in zip(rules[::2], rules[1::2]):
        if p.scheme in ("http", "https") and re.fullmatch(host, (p.netloc or "").lower()) and re.fullmatch(path, p.path.rstrip("/") or "/"):
            v = parse_qs(p.query).get("v", [""])[0]
            if p.path.startswith("/watch") and not re.fullmatch(r"[\w-]{6,}", v):
                return None
            return f"https://{p.netloc.lower()}{p.path.rstrip('/')}" + (f"?v={v}" if p.path.startswith("/watch") else "")
    return None


# ---- planning -------------------------------------------------------------------------------------------------------

def plan(waiting, used, at, cfg, zone):
    """Times for `waiting` posts on one platform, given the times already `used` there. Pure, so it is easy to test."""
    gap, most = timedelta(hours=cfg["post_gap_hours"]), cfg["posts_per_day"]
    first, last = time(cfg["post_from"]), cfg["post_to"]
    out, used = [], sorted(used)
    t = max([at] + [u + gap for u in used])
    for _ in range(waiting):
        while True:
            here = t.astimezone(zone)
            opens = datetime.combine(here.date(), first, zone)
            closes = datetime.combine(here.date(), time(0), zone) + timedelta(hours=last)
            if here < opens:
                t = opens.astimezone(timezone.utc)
                continue
            if here >= closes or sum(u.astimezone(zone).date() == here.date() for u in used) >= most:
                t = datetime.combine(here.date() + timedelta(days=1), first, zone).astimezone(timezone.utc)
                continue
            break
        out.append(t)
        used.append(t)
        t += gap
    return out


def replan(c):
    """Gives every waiting post a time. Runs after each change, so a late post moves the next ones."""
    cfg = db.settings(c)
    zone, at = ZoneInfo(cfg["timezone"]), now()
    c.execute("SELECT pg_advisory_xact_lock(7202)")
    for platform in PLACES:
        rows = c.execute(ALL + "WHERE p.platform=%s AND p.state='queued' ORDER BY p.id", (platform,)).fetchall()
        live = [r["id"] for r in rows if r["live"]]
        used = [r["posted_at"] for r in c.execute("SELECT coalesce(posted_at,sent_at) posted_at FROM posts WHERE platform=%s AND state IN ('sending','posted','submitted') AND coalesce(posted_at,sent_at)>%s", (platform, at - timedelta(days=2)))]
        for pid, t in zip(live, plan(len(live), used, at, cfg, zone)):
            c.execute("UPDATE posts SET due_at=%s WHERE id=%s", (t, pid))
        c.execute("UPDATE posts SET due_at=NULL WHERE id=ANY(%s)", ([r["id"] for r in rows if not r["live"]],))


def add(c, clip_id):
    """Queues an approved clip once for each platform its campaign allows and you use."""
    from ..studio import clips
    k = clips.get(c, clip_id)
    for p in clips.platforms(c, k["facts"]):
        c.execute("INSERT INTO posts(clip_id,platform) VALUES(%s,%s) ON CONFLICT DO NOTHING", (clip_id, p))
    replan(c)


def drop(c, clip_id):
    """Takes a clip's waiting posts out of the queue. Posts already made stay on record."""
    c.execute("DELETE FROM posts WHERE clip_id=%s AND state='queued'", (clip_id,))
    replan(c)


def is_posted(c, clip_id):
    return bool(c.execute("SELECT 1 FROM posts WHERE clip_id=%s AND state IN ('sending','posted','submitted')", (clip_id,)).fetchone())


# ---- what you see ---------------------------------------------------------------------------------------------------

def get(c, pid):
    r = c.execute(ALL + "WHERE p.id=%s", (pid,)).fetchone()
    return view(r) if r else None


def view(r):
    at, minutes = now(), r["facts"].get("submit_minutes")
    r["text"] = r["final_text"] or post.final(r["caption"] or "", r["facts"], r["platform"])
    r["deadline"] = r["posted_at"] + timedelta(minutes=minutes) if r["posted_at"] and minutes else None
    r["late"] = bool(r["deadline"] and at > r["deadline"] and r["state"] == "posted")
    r["ready"] = r["state"] == "queued" and r["live"] and r["due_at"] is not None and r["due_at"] <= at + timedelta(minutes=1)
    r["keep_until"] = r["posted_at"] + timedelta(days=r["facts"]["keep_days"]) if r["posted_at"] and r["facts"].get("keep_days") else None
    r["held"] = None if r["live"] or r["state"] != "queued" else (
        "Testing only, so it is never posted" if r["no_post"] else "The campaign isn't accepting clips" if r["cstate"] != "joined" else "The clip needs your approval again")
    return r


def board(c):
    """Everything on the desk: to submit, ready, planned, held and done."""
    rows = [view(r) for r in c.execute(ALL + "WHERE p.state IN ('queued','sending','posted') OR p.submitted_at>now()-interval '14 days' ORDER BY p.due_at NULLS LAST, p.id").fetchall()]
    far = datetime.max.replace(tzinfo=timezone.utc)
    return dict(submit=sorted((r for r in rows if r["state"] == "posted"), key=lambda r: r["deadline"] or far),
                sending=[r for r in rows if r["state"] == "sending"],
                ready=[r for r in rows if r["ready"]], planned=[r for r in rows if r["state"] == "queued" and r["live"] and not r["ready"]],
                held=[r for r in rows if r["held"]], done=sorted((r for r in rows if r["state"] == "submitted"), key=lambda r: r["submitted_at"], reverse=True))


def refresh(c, r):
    """Reads the campaign's public page again before you post, unless that was done in the last 15 minutes."""
    row = c.execute("SELECT source_key,external_id,url FROM campaigns WHERE id=%s", (r["cid"],)).fetchone()
    if r["state"] == "queued" and row["source_key"] == "contentrewards" and not row["external_id"].startswith("pasted-") and r["checked"] < now() - timedelta(minutes=15):
        jobs.enqueue(c, "fetch_campaign", {"key": row["source_key"], "external_id": row["external_id"], "url": row["url"]}, dedupe=f"fetch:{row['source_key']}:{row['external_id']}")


# ---- what you do ----------------------------------------------------------------------------------------------------

def _link(c, r, url):
    """(clean link, error). An empty link is allowed until you submit."""
    if not url.strip():
        return r["url"], None
    link = clean_link(r["platform"], url)
    if not link:
        return None, f"That isn't a link to a post on {r['platform']}. Open your post there, copy its link and paste it here."
    if c.execute("SELECT 1 FROM posts WHERE url=%s AND id<>%s", (link, r["id"])).fetchone():
        return None, "You already used that link for another post."
    return link, None


def posted(pid, url="", minutes_ago=0):
    """You posted it: the countdown starts. Returns an error message or None."""
    if not 0 <= minutes_ago <= 7 * 1440:
        return "Say how many minutes ago you posted it."
    with db.tx() as c:
        c.execute("SELECT 1 FROM posts WHERE id=%s FOR UPDATE", (pid,))
        r = get(c, pid)
        if not r:
            return "That post no longer exists."
        if r["state"] != "queued" and not (r["state"] == "sending" and r["auto_error"]):
            return "This one is being posted now." if r["state"] == "sending" else "This one is already marked as posted."
        link, err = _link(c, r, url)
        if err:
            return err
        # the caption is kept as it was, so a later rule change doesn't rewrite the record
        c.execute("UPDATE posts SET state='posted', posted_at=%s, url=%s, final_text=%s, reminded=1, auto_error=NULL WHERE id=%s", (now() - timedelta(minutes=minutes_ago), link, r["text"], pid))
        db.log(c, "You", f"Posted on {r['platform']}: {r['title']}", r["cid"])
        replan(c)


def set_link(pid, url):
    with db.tx() as c:
        r = get(c, pid)
        if not r or r["state"] == "queued":
            return "Mark it as posted first."
        if not url.strip():
            return "Paste the link first."
        link, err = _link(c, r, url)
        if err:
            return err
        c.execute("UPDATE posts SET url=%s, auto_error=NULL WHERE id=%s", (link, pid))  # with a link, the autopilot may submit it


def submitted(pid, url=""):
    with db.tx() as c:
        c.execute("SELECT 1 FROM posts WHERE id=%s FOR UPDATE", (pid,))
        r = get(c, pid)
        if not r or r["state"] != "posted":
            return "Mark it as posted first."
        link, err = _link(c, r, url)
        if err or not link:
            return err or "Paste the post's link first."
        c.execute("UPDATE posts SET url=%s WHERE id=%s", (link, pid))
        mark_submitted(c, pid, "You")


def mark_submitted(c, pid, actor):
    """Records the submission with the pay terms of that moment."""
    r = get(c, pid)
    c.execute("UPDATE posts SET state='submitted', submitted_at=now(), auto_error=NULL, terms=%s WHERE id=%s", (Jsonb(books.terms(r["facts"], r["platform"], r["source_key"])), pid))
    late = f", {round((now() - r['deadline']).total_seconds() / 60)} minutes late" if r["late"] else ""
    db.log(c, actor, f"Submitted the {r['platform']} link{late}: {r['title']}", r["cid"])


def undo(pid):
    """Takes back the last step, for a button pressed by mistake."""
    with db.tx() as c:
        r = get(c, pid)
        if not r or r["state"] not in ("posted", "submitted"):
            return "There is nothing to undo."
        if r["state"] == "submitted":
            if r["review"] != "waiting" or c.execute("SELECT 1 FROM money WHERE post_id=%s", (pid,)).fetchone():
                return "This post has a decision or a payout on record. Remove those first."
            c.execute("UPDATE posts SET state='posted', submitted_at=NULL WHERE id=%s", (pid,))
        else:
            c.execute("UPDATE posts SET state='queued', posted_at=NULL, url=NULL, final_text=NULL, sent_at=NULL, request_id=NULL, auto_error='You took this one back, so it waits for you' WHERE id=%s", (pid,))
            replan(c)
        db.log(c, "You", f"Took back a step for {r['platform']}: {r['title']}", r["cid"])


def release(pid):
    """Clears a problem, so the autopilot may take the post again."""
    with db.tx() as c:
        r = get(c, pid)
        if not r or not r["auto_error"]:
            return "There is no problem to clear."
        # one that may already be live goes back only because you looked and said it isn't
        c.execute("UPDATE posts SET auto_error=NULL, submit_tries=submit_tries+1, state=CASE WHEN state='sending' THEN 'queued' ELSE state END WHERE id=%s", (pid,))
        db.log(c, "You", f"Told the autopilot to try again: {r['platform']}, {r['title']}", r["cid"])
        replan(c)


def skip(pid):
    with db.tx() as c:
        r = get(c, pid)
        if not r or r["state"] != "queued":
            return "Only a waiting post can be skipped."
        c.execute("UPDATE posts SET state='skipped', due_at=NULL WHERE id=%s", (pid,))
        db.log(c, "You", f"Skipped {r['platform']} for: {r['title']}", r["cid"])
        replan(c)


# ---- reminders ------------------------------------------------------------------------------------------------------

def reminders():
    """New reminders for the browser add-on to show. Each is given once."""
    out = []
    with db.tx() as c:
        from ..autopilot import pilot
        paused, auto = db.settings(c)["paused"], pilot.ready(c)
        why = pilot.brake(c)
        if why and not c.execute("SELECT 1 FROM settings WHERE key='brake_told' AND value=to_jsonb(%s::text)", (why,)).fetchone():
            db.note(c, "brake_told", why)
            out.append(dict(id="brake", title="The autopilot stopped itself", message=why, path="/autopilot"))
        for r in c.execute(ALL + "WHERE p.state IN ('queued','posted') ORDER BY p.id FOR UPDATE OF p").fetchall():
            view(r)
            stage, title = 0, ""
            if r["ready"] and not paused and (not auto or r["auto_error"]):
                stage, title = 1, f"Ready to post on {r['platform']}"
            elif r["deadline"]:
                left = (r["deadline"] - now()).total_seconds() / 60
                stage = 4 if left <= 0 else 3 if left <= 7 else 2 if left <= 20 else 0
                title = f"The time to submit your {r['platform']} link has passed" if stage == 4 else f"{max(1, round(left))} minutes left to submit your {r['platform']} link"
            if stage > r["reminded"]:
                c.execute("UPDATE posts SET reminded=%s WHERE id=%s", (stage, r["id"]))
                out.append(dict(id=f"post-{r['id']}-{stage}", title=title, message=f"{r['campaign']}: {r['title']}"[:180], path=f"/posts/{r['id']}"))
    return out
