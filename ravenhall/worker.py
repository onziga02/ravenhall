"""The background workers. "main" schedules scans and reads campaigns; "media" does the slow video work."""
import logging
import sys
import time

from . import pipeline
from .core import db, jobs
from .media import downloads, moments, transcribe, vault
from .sources import link, scout
from .studio import clips

HANDLERS = {"scan_source": scout.scan_source, "fetch_campaign": scout.fetch_campaign, "read_brief": pipeline.read_brief,
            "check_footage": vault.check, "transcribe": transcribe.transcribe, "find_moments": moments.find,
            "make_preview": vault.make_preview, "make_clip": clips.make_clip, "check_clip": clips.check_clip, "read_joined": link.read_joined, "get_footage": downloads.get_footage, "on_failed": vault.on_failed}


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
        c.execute("DELETE FROM jobs WHERE state='done' AND finished_at < now()-interval '7 days'")


def seen(lane):
    with db.tx() as c:
        c.execute("INSERT INTO settings VALUES(%s,to_jsonb(now())) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (f"{lane}_seen",))


def main(lane):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    db.init()
    logging.info("RAVENHALL %s worker started", lane)
    while True:
        try:
            while True:
                seen(lane)
                if lane == "main":
                    schedule()
                if not jobs.run_one(HANDLERS, lane):
                    break
        except Exception:  # for example, the database restarting
            logging.exception("worker problem, trying again")
        time.sleep(3)


if __name__ == "__main__":
    main("media" if "media" in sys.argv[1:] else "main")
