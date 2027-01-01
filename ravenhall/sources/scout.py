"""The Scout's jobs: scan a site's public list, then read each campaign page."""
from psycopg.types.json import Jsonb

from .. import pipeline
from ..core import db, jobs
from . import sites
from .fetch import Blocked, Fetcher, Gone, SlowDown

fetcher = Fetcher()


def _health(key, health, error=None, disable=False):
    with db.tx() as c:
        c.execute("UPDATE sources SET health=%s, last_error=%s, last_scan=now(), enabled=enabled AND NOT %s WHERE key=%s",
                  (health, error, disable, key))
        if disable:
            db.log(c, "Scout", f"Stopped reading {key}: {error}")


def _fetch(key, url):
    try:
        return fetcher.page(url)
    except Blocked as e:
        _health(key, "blocked", str(e), disable=True)
        raise jobs.GiveUp(str(e)) from e
    except SlowDown as e:
        _health(key, "waiting", str(e))
        raise jobs.Later(str(e), 60) from e


def _source(key):
    with db.tx() as c:
        s = c.execute("SELECT * FROM sources WHERE key=%s AND enabled", (key,)).fetchone()
        return s, db.settings(c)


def scan_source(key):
    src, cfg = _source(key)
    if not src:
        return
    try:
        html = _fetch(key, src["list_url"])
    except Gone as e:
        _health(key, "problem", "The campaign list has moved")
        raise jobs.GiveUp("The campaign list has moved") from e
    found = sites.links(key, src["list_url"], html)
    if not found:
        _health(key, "problem", "No campaigns found. The page may have changed.")
        raise jobs.GiveUp("No campaigns found on the list page")
    with db.tx() as c:
        # campaigns you care about are rechecked even when they drop off the list
        mine = c.execute("SELECT external_id,url FROM campaigns WHERE source_key=%s AND state IN "
                         "('joined','paused','waiting','needs_answer') AND url IS NOT NULL", (key,)).fetchall()
        # then campaigns never seen before, then the ones read longest ago
        seen = {r["external_id"]: r["updated_at"] for r in c.execute("SELECT external_id,updated_at FROM campaigns WHERE source_key=%s", (key,))}
        found.sort(key=lambda f: (f[0] in seen, seen.get(f[0]) or 0))
        todo = {**{r["external_id"]: r["url"] for r in mine}, **dict(found[:cfg["max_campaigns_per_scan"]])}
        for ext, url in todo.items():
            jobs.enqueue(c, "fetch_campaign", {"key": key, "external_id": ext, "url": url}, dedupe=f"fetch:{key}:{ext}")
    _health(key, "working")


def fetch_campaign(key, external_id, url):
    src, _ = _source(key)
    if not src:
        return
    try:
        title, body = sites.text(_fetch(key, url))
    except Gone:
        with db.tx() as c:
            row = c.execute("SELECT id,facts FROM campaigns WHERE source_key=%s AND external_id=%s FOR UPDATE", (key, external_id)).fetchone()
            if row:
                c.execute("UPDATE campaigns SET facts=%s WHERE id=%s", (Jsonb({**row["facts"], "open": False}), row["id"]))
                db.log(c, "Scout", "The campaign page is gone", row["id"])
                pipeline.rejudge(c, row["id"])
        return
    body = sites.CLEAN.get(key, str)(body)
    if not sites.readable(body):
        raise jobs.GiveUp("This campaign only shows its details after login. Paste its brief if you want it.")
    pipeline.save_brief(key, external_id, title or "Untitled campaign", body, url)
