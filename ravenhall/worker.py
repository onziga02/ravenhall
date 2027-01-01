"""The background worker: schedules scans and runs jobs."""
import logging
import time

from . import pipeline
from .core import db, jobs
from .sources import scout

HANDLERS = {"scan_source": scout.scan_source, "fetch_campaign": scout.fetch_campaign, "read_brief": pipeline.read_brief}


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
        c.execute("INSERT INTO settings VALUES('worker_seen',to_jsonb(now())) ON CONFLICT(key) DO UPDATE SET value=excluded.value")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    db.init()
    logging.info("RAVENHALL worker started")
    while True:
        try:
            schedule()
            while jobs.run_one(HANDLERS):
                schedule()
        except Exception:  # for example, the database restarting
            logging.exception("worker problem, trying again")
        time.sleep(3)


if __name__ == "__main__":
    main()
