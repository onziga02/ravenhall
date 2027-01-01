"""The background workers. "main" schedules scans and reads campaigns; "media" does the slow video work."""
import logging
import sys
import time

from . import pipeline
from .autopilot import pilot, poster, rewards
from .core import config, db, jobs
from .money import books
from .media import downloads, moments, transcribe, vault
from .sources import link, scout
from .studio import clips, trial

HANDLERS = {"scan_source": scout.scan_source, "fetch_campaign": scout.fetch_campaign, "read_brief": pipeline.read_brief,
            "check_footage": vault.check, "transcribe": transcribe.transcribe, "find_moments": moments.find,
            "make_preview": vault.make_preview, "make_clip": clips.make_clip, "check_clip": clips.check_clip, "try_ai": trial.run, "read_joined": link.read_joined, "get_footage": downloads.get_footage, "youtube_views": books.youtube_views, "rewards_sync": rewards.sync, "check_accounts": poster.accounts,
            "send_post": pilot.send_post, "watch_post": pilot.watch_post, "submit_post": pilot.submit_post, "on_failed": vault.on_failed}


def schedule():
    """Queue a scan for each source that is due."""
    with db.tx() as c:
        cfg = db.settings(c)
        if cfg["paused"]:
            return
        for s in c.execute("SELECT key FROM sources WHERE enabled AND (last_scan IS NULL OR last_scan < now()-make_interval(mins=>%s))",
                           (cfg["scan_minutes"],)).fetchall():
            if not c.execute("SELECT 1 FROM jobs WHERE kind='scan_source' AND payload->>'key'=%s AND created_at > now()-make_interval(mins=>%s)",
                             (s["key"], cfg["scan_minutes"])).fetchone():
                jobs.enqueue(c, "scan_source", {"key": s["key"]}, dedupe=f"scan:{s['key']}")
        if config.YOUTUBE_API_KEY and not c.execute("SELECT 1 FROM jobs WHERE kind='youtube_views' AND created_at>now()-interval '6 hours'").fetchone():
            jobs.enqueue(c, "youtube_views", dedupe="youtube_views")
        c.execute("DELETE FROM jobs WHERE state='done' AND finished_at < now()-interval '7 days'")


last_tick = 0.0


def autopilot():
    """Once a minute."""
    global last_tick
    if time.time() - last_tick < 60:
        return
    last_tick = time.time()
    with db.tx() as c:
        if db.settings(c)["paused"]:
            return
        if db.secret(c, "UPLOAD_POST_KEY") and not c.execute("SELECT 1 FROM jobs WHERE kind='check_accounts' AND created_at>now()-interval '6 hours'").fetchone():
            jobs.enqueue(c, "check_accounts", dedupe="check_accounts")
    pilot.tick()


READING = 4  # raise this when the rule-reading code improves, so joined campaigns are read again


def reread():
    with db.tx() as c:
        old = c.execute("SELECT value v FROM settings WHERE key='reading'").fetchone()
        if old and old["v"] == READING:
            return
        db.note(c, "reading", READING)
        c.execute("UPDATE campaigns SET link_checked=NULL WHERE state IN ('joined','paused')")
        for b in c.execute("SELECT max(b.id) id FROM briefs b JOIN campaigns c ON c.id=b.campaign_id WHERE c.state IN ('joined','paused') GROUP BY c.id").fetchall():
            jobs.enqueue(c, "read_brief", {"brief_id": b["id"]}, dedupe=f"read:{b['id']}")


def seen(lane):
    with db.tx() as c:
        c.execute("INSERT INTO settings VALUES(%s,to_jsonb(now())) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (f"{lane}_seen",))


def main(lane):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    db.init()
    if lane == "main":
        reread()
    logging.info("RAVENHALL %s worker started", lane)
    while True:
        try:
            while True:
                seen(lane)
                if lane == "main":
                    schedule()
                    autopilot()
                if not jobs.run_one(HANDLERS, lane):
                    break
        except Exception:  # for example, the database restarting
            logging.exception("worker problem, trying again")
        time.sleep(3)


if __name__ == "__main__":
    main("media" if "media" in sys.argv[1:] else "main")
