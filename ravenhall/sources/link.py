"""Works with the browser add-on, which reads joined campaign pages through the person's own sign-in."""
from ..core import db, jobs
from ..media import downloads
from . import docs, sites

KEY = "contentrewards"


def todo():
    """Campaign ids the add-on should read now: joined ones every hour, possible ones twice a day."""
    with db.tx() as c:
        cfg = db.settings(c)
        c.execute("INSERT INTO settings VALUES('link_seen',to_jsonb(now())) ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        refused = c.execute("SELECT 1 FROM settings WHERE key='link_refused' AND (value#>>'{}')::timestamptz > now()-interval '1 day'").fetchone()
        if cfg["paused"] or refused or not c.execute("SELECT 1 FROM sources WHERE key=%s AND enabled", (KEY,)).fetchone():
            return []
        return [r["external_id"] for r in c.execute(
            "SELECT external_id FROM campaigns WHERE source_key=%s AND external_id NOT LIKE 'pasted-%%' AND ("
            "state IN ('joined','paused') AND coalesce(link_checked,'-infinity') < now()-interval '1 hour' OR "
            "state IN ('waiting','needs_answer') AND coalesce(link_checked,'-infinity') < now()-interval '12 hours') "
            "ORDER BY (state IN ('joined','paused')) DESC, link_checked NULLS FIRST, score DESC NULLS LAST LIMIT 6", (KEY,))]


def page(ext, status, html):
    """Takes one page from the add-on. Returns True when the add-on should stop for now."""
    if status in (401, 403, 429, 451):
        with db.tx() as c:
            c.execute("INSERT INTO settings VALUES('link_refused',to_jsonb(now())) ON CONFLICT(key) DO UPDATE SET value=excluded.value")
            db.note(c, "link_state", "refused")
            db.log(c, "Scout", f"Content Rewards refused the add-on ({status}), so it waits a day")
        return True
    if status != 200:
        with db.tx() as c:
            c.execute("UPDATE campaigns SET link_checked=now() WHERE source_key=%s AND external_id=%s", (KEY, ext))
        return False
    title, state, text = sites.joined(html)
    with db.tx() as c:
        db.note(c, "link_state", state if state == "signed_out" else "signed_in")
        if state == "signed_out":
            return True
        row = c.execute("UPDATE campaigns SET link_checked=now() WHERE source_key=%s AND external_id=%s RETURNING id,state", (KEY, ext)).fetchone()
        if state != "joined" or row and row["state"] == "declined":  # "Not for me" wins over having joined
            return False
        if not row:  # joined before RAVENHALL had found it
            url = f"https://contentrewards.com/c/campaigns/{ext}"
            row = c.execute("INSERT INTO campaigns(source_key,external_id,url,title,state,link_checked) VALUES(%s,%s,%s,%s,'joined',now()) RETURNING id,state",
                            (KEY, ext, url, title or "Untitled campaign")).fetchone()
            jobs.enqueue(c, "fetch_campaign", {"key": KEY, "external_id": ext, "url": url}, dedupe=f"fetch:{KEY}:{ext}")
            db.log(c, "Scout", "Noticed that you joined this campaign", row["id"])
        elif row["state"] not in ("joined", "paused"):
            c.execute("UPDATE campaigns SET state='joined', updated_at=now() WHERE id=%s", (row["id"],))
            db.log(c, "Scout", "Noticed that you joined this campaign", row["id"])
            downloads.collect(c, row["id"])
        if text:
            jobs.enqueue(c, "read_joined", {"campaign_id": row["id"], "text": text}, dedupe=f"joined:{row['id']}")
    return False


def read_doc(http, doc_id):
    """A public Google Doc as text. The web version keeps its tables apart; the plain version is the fallback."""
    at = f"https://docs.google.com/document/d/{doc_id}/export?format="
    try:
        page = downloads.small(http, at + "html", 15_000_000)
        if "accounts.google.com" not in page[:3000] and len(text := docs.text(page)) > 40:
            return text
    except (jobs.GiveUp, ValueError):
        pass
    body = downloads.small(http, at + "txt")
    if "<html" in body[:500].lower():
        raise jobs.GiveUp("The link isn't open to everyone, or no longer exists.")
    return body.replace("\ufeff", "").replace("\r", "").strip()


def read_joined(campaign_id, text, http=None):
    """Adds the rule documents the page links to, then has everything read."""
    from .. import pipeline
    out = [text]
    links = [u for u in dict.fromkeys(downloads.URL.findall(text)) if downloads.kind(u) == "doc"][:5]
    with http or downloads.client() as http:
        for url in links:
            try:
                out.append("Rules document\n" + read_doc(http, downloads.drive_id(url))[:60000])
            except jobs.GiveUp as e:
                out.append(f"RAVENHALL could not open a rules document: {url}")
                with db.tx() as c:
                    db.log(c, "Scout", f"Could not open a rules document: {e}", campaign_id)
    with db.tx() as c:
        pipeline.set_linked_rules(c, campaign_id, "\n\n".join(out))
