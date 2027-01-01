"""The engine: a job queue in the database with retries and no duplicate work."""
import logging

from psycopg.types.json import Jsonb

from . import db

log = logging.getLogger("ravenhall.jobs")
STUCK_MINUTES = 15


class GiveUp(Exception):
    """Retrying will not help. The message is shown to the person."""


class Later(Exception):
    """Not an error: run again after some minutes without using up an attempt."""

    def __init__(self, reason, minutes):
        super().__init__(reason)
        self.minutes = minutes


def enqueue(c, kind, payload=None, dedupe=None, delay_seconds=0):
    c.execute("INSERT INTO jobs(kind,payload,dedupe,run_at) VALUES(%s,%s,%s,now()+make_interval(secs=>%s)) "
              "ON CONFLICT DO NOTHING", (kind, Jsonb(payload or {}), dedupe, delay_seconds))


def recover(c):
    """Jobs left running by a crash go back in the queue, or fail if they have crashed too often."""
    c.execute("UPDATE jobs SET state=CASE WHEN attempts>=max_attempts THEN 'failed' ELSE 'queued' END, "
              "error='The machine stopped during this job.', locked_at=NULL "
              "WHERE state='running' AND locked_at < now()-make_interval(mins=>%s)", (STUCK_MINUTES,))


def claim():
    with db.tx() as c:
        if db.settings(c)["paused"]:
            return None
        recover(c)
        return c.execute(
            "UPDATE jobs SET state='running', attempts=attempts+1, locked_at=now() WHERE id=("
            "SELECT id FROM jobs WHERE state='queued' AND run_at<=now() ORDER BY run_at,id "
            "FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *").fetchone()


def run_one(handlers) -> bool:
    """Run the next ready job. Returns False when there is nothing to do."""
    job = claim()
    if not job:
        return False
    try:
        if job["kind"] not in handlers:
            raise GiveUp(f"No handler for job type {job['kind']}")
        handlers[job["kind"]](**job["payload"])
    except Later as e:
        with db.tx() as c:
            c.execute("UPDATE jobs SET state='queued', attempts=attempts-1, error=%s, "
                      "run_at=now()+make_interval(mins=>%s) WHERE id=%s", (str(e), e.minutes, job["id"]))
    except Exception as e:  # one broken job must never stop the machine
        final = isinstance(e, GiveUp) or job["attempts"] >= job["max_attempts"]
        if not isinstance(e, GiveUp):
            log.exception("job %s failed", job["id"])
        with db.tx() as c:
            c.execute("UPDATE jobs SET state=%s, error=%s, run_at=now()+make_interval(secs=>%s), "
                      "finished_at=CASE WHEN %s THEN now() END WHERE id=%s",
                      ("failed" if final else "queued", f"{type(e).__name__}: {e}"[:500],
                       60 * 4 ** (job["attempts"] - 1), final, job["id"]))
    else:
        with db.tx() as c:
            c.execute("UPDATE jobs SET state='done', error=NULL, finished_at=now() WHERE id=%s", (job["id"],))
    return True
