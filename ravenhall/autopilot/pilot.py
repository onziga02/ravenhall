"""The autopilot: joins, approves, posts and submits without you, inside limits you set.

It acts only when all three connections work, never posts a clip it couldn't also submit, and stops itself when a campaign site objects."""
import time
import uuid
from datetime import timedelta

import httpx

from ..core import config, db, jobs
from ..publishing import desk
from ..studio import clips
from . import poster, rewards


def on(c):
    return bool(db.settings(c)["autopilot_on"]) and not brake(c)


def brake(c):
    r = c.execute("SELECT value v FROM settings WHERE key='autopilot_brake'").fetchone()
    return r["v"] if r else None


def linked(c):
    r = c.execute("SELECT value v FROM settings WHERE key='poster'").fetchone()
    return r["v"] if r and db.secret(c, "ZERNIO_API_KEY") else dict(user={}, linked=[])


def connected(c):
    return bool(config.ai_key(c)[0] and rewards.connected(c) and linked(c)["linked"])


def ready(c):
    """Everything is connected, and you pressed Start."""
    return on(c) and connected(c)


def switch(want):
    with db.tx() as c:
        db.set_setting(c, "autopilot_on", want)
        c.execute("DELETE FROM settings WHERE key='autopilot_brake'")
        db.note(c, "autopilot_since", time.time())
        c.execute("UPDATE posts SET flagged=false WHERE flagged")
        db.log(c, "You", "Switched autopilot " + ("on" if want else "off"))


def watch(c):
    """Stops the autopilot when a site objects, because carrying on could cost you the account."""
    since = c.execute("SELECT (value#>>'{}')::float v FROM settings WHERE key='autopilot_since'").fetchone()
    last = c.execute("SELECT review FROM posts WHERE review<>'waiting' AND reviewed_at>to_timestamp(%s) ORDER BY reviewed_at DESC, id DESC LIMIT 5", (since["v"] if since else 0,)).fetchall()
    why = None
    if c.execute("SELECT 1 FROM posts WHERE flagged").fetchone():
        why = "Content Rewards flagged one of your posts."
    elif sum(r["review"] == "rejected" for r in last) >= 3:
        why = f"{sum(r['review'] == 'rejected' for r in last)} of your last {len(last)} posts were rejected."
    if why and on(c):
        db.note(c, "autopilot_brake", why)
        db.log(c, "Autopilot", f"Stopped itself. {why}")


# ---- joining --------------------------------------------------------------------------------------------------------

ADDON = (1, 2)  # the first version that can join


def addon_ok(c):
    """True when the add-on reported in lately and is new enough."""
    r = c.execute("SELECT (value#>>'{}')::timestamptz>now()-interval '40 minutes' ok FROM settings WHERE key='link_seen'").fetchone()
    v = c.execute("SELECT value v FROM settings WHERE key='link_version'").fetchone()
    return bool(r and r["ok"] and v and tuple(int(x) for x in v["v"].split(".") if x.isdigit()) >= ADDON)


def to_join():
    """The next campaign for the browser add-on to join, or None. Each is tried at most twice."""
    with db.tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(7203)")
        cfg = db.settings(c)
        if cfg["paused"] or not ready(c):
            return None
        if c.execute("SELECT 1 FROM settings WHERE key='link_refused' AND (value#>>'{}')::timestamptz > now()-interval '1 day'").fetchone():
            return None
        n = c.execute("SELECT count(*) FILTER (WHERE join_at>now()-interval '1 day') today, count(*) FILTER (WHERE join_at>now()-interval '20 minutes') just, "
                      "count(*) FILTER (WHERE state='joined' AND NOT no_post) busy FROM campaigns").fetchone()
        if n["just"] or n["today"] >= cfg["joins_per_day"] or n["busy"] >= cfg["max_joined"]:
            return None
        # only clear campaigns: rules read by AI, nothing worrying in them, and a platform you have linked
        for r in c.execute("SELECT c.* FROM campaigns c WHERE c.source_key='contentrewards' AND c.external_id NOT LIKE 'pasted-%%' AND c.state='waiting' AND c.verdict='take' AND c.score>=%s "
                           "AND NOT c.no_post AND c.updated_at>now()-interval '3 hours' AND c.join_tries<2 AND (c.join_note IS NULL) "
                           "AND (SELECT read_by FROM briefs WHERE campaign_id=c.id ORDER BY version DESC LIMIT 1)='code and AI' ORDER BY c.score DESC, c.id", (cfg["join_score"],)).fetchall():
            f = r["facts"]
            if f.get("red_flags") or f.get("gambling") or not set(f.get("platforms", [])) & set(linked(c)["linked"]) & set(cfg["platforms"]):
                continue
            # a rule nobody understands is left to you. Questions about footage or hidden rules are answered by joining.
            if c.execute("SELECT 1 FROM rules WHERE brief_id=(SELECT max(id) FROM briefs WHERE campaign_id=%s) AND blocking AND status='unclear' AND key NOT IN ('footage','hidden_rules')", (r["id"],)).fetchone():
                continue
            c.execute("UPDATE campaigns SET join_at=now(), join_tries=join_tries+1 WHERE id=%s", (r["id"],))
            db.log(c, "Autopilot", f"Joining this campaign (score {r['score']})", r["id"])
            return r["external_id"]


def join_result(ext, ok, note):
    """The add-on says how it went. A joined page is then read the usual way."""
    with db.tx() as c:
        r = c.execute("UPDATE campaigns SET join_note=%s WHERE source_key='contentrewards' AND external_id=%s AND join_at>now()-interval '1 hour' RETURNING id",
                      (None if ok else note[:500] or "No reason", ext)).fetchone()
        if r:
            db.log(c, "Autopilot", "Joined this campaign" if ok else f"Could not join: {note[:300]}", r["id"])


# ---- approving ------------------------------------------------------------------------------------------------------

EXTRA = [dict(label="Worth posting", told="A stranger would understand the clip without the rest of the video, and it shows something worth watching rather than an empty or broken stretch."),
         dict(label="Safe to post", told="It shows nothing false, hateful, sexual, dangerous or private that could get the account into trouble.")]


def may_approve(c, k):
    """True when this clip may be approved without you, so long as AI checks every rule on it."""
    read = c.execute("SELECT read_by FROM briefs WHERE campaign_id=%s ORDER BY version DESC LIMIT 1", (k["campaign_id"],)).fetchone()
    no_post = c.execute("SELECT no_post FROM campaigns WHERE id=%s", (k["campaign_id"],)).fetchone()["no_post"]
    return bool(on(c) and config.ai_key(c)[0] and not no_post and k["cstate"] == "joined" and read and read["read_by"] == "code and AI")


def another(c, footage_id):
    """When a clip isn't good enough, tries the next best moment of the same video."""
    want = db.settings(c)["auto_clips"]
    n = c.execute("SELECT count(*) al, count(*) FILTER (WHERE k.state IN ('making','checking','passed','approved')) good FROM clips k JOIN moments m ON m.id=k.moment_id WHERE m.footage_id=%s", (footage_id,)).fetchone()
    if n["good"] < want and n["al"] < want * 3:
        m = c.execute("SELECT id FROM moments WHERE footage_id=%s AND state='suggested' AND score>=50 AND id NOT IN (SELECT moment_id FROM clips) ORDER BY score DESC, start_s LIMIT 1", (footage_id,)).fetchone()
        if m:
            clips.create(c, m["id"])


# ---- posting and submitting -----------------------------------------------------------------------------------------

def blocker(c, r):
    """Why this post can't go out by itself, or None."""
    if not ready(c):
        return "The autopilot isn't fully connected"
    if r["auto_error"]:
        return r["auto_error"]
    if r["platform"] not in linked(c)["linked"]:
        return f"Your {r['platform']} account isn't linked"
    camp = c.execute("SELECT cr_id,cr_live,source_key FROM campaigns WHERE id=%s", (r["cid"],)).fetchone()
    if camp["source_key"] != "contentrewards":
        return "Only Content Rewards lets RAVENHALL submit links"
    if not camp["cr_id"] or not camp["cr_live"]:
        return "Content Rewards doesn't list this campaign as open for automatic submission"
    if c.execute("SELECT count(*) n FROM posts WHERE state IN ('sending','posted') OR state='submitted' AND review='waiting'").fetchone()["n"] >= db.settings(c)["max_waiting"]:
        return "Enough posts are already waiting for a decision"


def tick():
    """Runs every minute: starts whatever is due."""
    with db.tx() as c:
        watch(c)
        if rewards.connected(c):
            last = c.execute("SELECT (value#>>'{}')::float v FROM settings WHERE key='rewards_sync'").fetchone()
            new = c.execute("SELECT 1 FROM campaigns WHERE state='joined' AND NOT no_post AND source_key='contentrewards' AND cr_id IS NULL").fetchone()
            if not last or last["v"] < time.time() - (1800 if new else 10800):
                jobs.enqueue(c, "rewards_sync", dedupe="rewards_sync")
        if not ready(c):
            return
        for r in c.execute(desk.ALL + "WHERE p.state IN ('queued','posted') ORDER BY p.due_at NULLS LAST").fetchall():
            desk.view(r)
            if r["ready"] and not blocker(c, r):
                if r["checked"] < desk.now() - timedelta(minutes=20):
                    desk.refresh(c, r)  # the campaign must still be open; the next round sends it
                else:
                    jobs.enqueue(c, "send_post", {"post_id": r["id"]}, dedupe=f"send:{r['id']}")
            elif r["state"] == "posted" and r["url"] and not r["auto_error"] and r["source_key"] == "contentrewards":
                jobs.enqueue(c, "submit_post", {"post_id": r["id"]}, dedupe=f"submit:{r['id']}")


def stuck(c, pid, why, state=None):
    """Leaves it to you, with the reason."""
    r = desk.get(c, pid)
    c.execute("UPDATE posts SET auto_error=%s, state=coalesce(%s,state) WHERE id=%s", (why[:300], state, pid))
    db.log(c, "Autopilot", f"Needs you: {r['platform']}, {r['title']}. {why[:200]}", r["cid"])


def send_post(post_id, http=None):
    with db.tx() as c:
        c.execute("SELECT 1 FROM posts WHERE id=%s FOR UPDATE", (post_id,))
        r = desk.get(c, post_id)
        if not r or r["state"] != "queued" or not r["ready"] or blocker(c, r):
            return
        if not clips.path_of(r["clip_id"]).is_file():
            return stuck(c, post_id, "The finished clip is missing. Make it again.")
        user, r["request_id"] = linked(c)["user"], str(uuid.uuid4())
        # saved before anything is sent, so a crash can never lead to a second upload
        c.execute("UPDATE posts SET state='sending', sent_at=now(), request_id=%s, final_text=%s WHERE id=%s", (r["request_id"], r["text"], post_id))
        jobs.enqueue(c, "watch_post", {"post_id": post_id}, dedupe=f"watch:{post_id}", delay_seconds=45)
    got = poster.send(r, user, http)
    if got != "sent":
        with db.tx() as c:
            stuck(c, post_id, got, "queued")
            desk.replan(c)


def watch_post(post_id, http=None):
    """Waits for the post to be live and for its link, then submits it."""
    with db.tx() as c:
        r = desk.get(c, post_id)
    if not r or r["auto_error"] or not (r["state"] == "sending" or r["state"] == "posted" and not r["url"]):
        return
    try:
        state, url, note = poster.status(r, http)
    except (httpx.HTTPError, ValueError):
        state, url, note = "waiting", None, ""
    old = desk.now() - r["sent_at"]
    with db.tx() as c:
        if state == "failed":
            stuck(c, post_id, f"{r['platform']} didn't accept it: {note}", "queued")
            return desk.replan(c)
        if state == "live":
            if note:
                db.log(c, "Autopilot", f"{r['platform']} posted it with a warning: {note}", r["cid"])
            link = desk.clean_link(r["platform"], url) if url else None
            if r["state"] == "sending":
                c.execute("UPDATE posts SET state='posted', posted_at=sent_at, reminded=1 WHERE id=%s", (post_id,))
                db.log(c, "Autopilot", f"Posted on {r['platform']}: {r['title']}", r["cid"])
                desk.replan(c)
            if link:
                c.execute("UPDATE posts SET url=%s WHERE id=%s", (link, post_id))
                return jobs.enqueue(c, "submit_post", {"post_id": post_id}, dedupe=f"submit:{post_id}")
        if old > timedelta(minutes=15 if state == "live" else 75):
            return stuck(c, post_id, "It is live, but its link hasn't come through. Paste the link and submit it." if state == "live" else
                         f"RAVENHALL can't tell whether it was posted. Look on your {r['platform']} account.")
    raise jobs.Later("Waiting for the post to go live.", 1)


def submit_post(post_id, http=None):
    with db.tx() as c:
        r = desk.get(c, post_id)
        camp = c.execute("SELECT cr_id FROM campaigns WHERE id=%s", (r["cid"],)).fetchone()["cr_id"] if r else None
    if not r or r["state"] != "posted" or not r["url"] or r["auto_error"]:
        return
    if not camp:
        with db.tx() as c:
            return stuck(c, post_id, "Content Rewards doesn't list this campaign for automatic submission. Submit the link yourself.")
    tries, err = r["submit_tries"], None
    try:
        with rewards.Client(http) as cr:
            cr.submit(camp, r["url"], f"{r['request_id'] or 'post-' + str(post_id)}-{tries}")
    except rewards.SignedOut as e:
        err = str(e)
    except (jobs.Later, httpx.HTTPError, RuntimeError, ValueError) as e:
        # the same key is used again, so it can't be submitted twice
        if desk.now() - r["posted_at"] < timedelta(minutes=45):
            raise jobs.Later(f"Content Rewards isn't answering: {type(e).__name__}", 1) from e
        err = "Content Rewards didn't answer in time. Submit the link yourself, or ask the campaign."
    except rewards.Refused as e:
        if e.code in rewards.SOON and desk.now() - r["posted_at"] < timedelta(minutes=45):
            raise jobs.Later(f"Content Rewards is busy: {e}", 1) from e
        # a fresh post can take a few minutes to become visible to them; each new try needs a new key
        if e.code == "invalid_request" and tries < 3:
            with db.tx() as c:
                c.execute("UPDATE posts SET submit_tries=submit_tries+1 WHERE id=%s", (post_id,))
            raise jobs.Later(f"Content Rewards couldn't read the post yet: {e}", 3) from e
        err = f"Content Rewards refused the link: {e}"
    with db.tx() as c:
        if err:
            stuck(c, post_id, err)
            jobs.enqueue(c, "rewards_sync", dedupe="rewards_sync")  # it may be there already
        else:
            desk.mark_submitted(c, post_id, "Autopilot")
