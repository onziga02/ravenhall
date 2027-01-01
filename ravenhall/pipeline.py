"""Moves a campaign through: found, rules read, scored, then waiting for the person."""
import hashlib
import re
import uuid

from psycopg.types.json import Jsonb

from .core import config, db, jobs
from .judge.score import judge
from .media import downloads, transcribe
from .rules import ai, reader
from .rules.extract import extract, sentences
from .publishing import desk
from .studio import clips

STATES = {
    "found": "Reading", "needs_answer": "Needs an answer", "waiting": "Waiting for you", "joined": "Joined",
    "paused": "Paused by campaign", "skipped": "Skipped by RAVENHALL", "declined": "You declined",
}
SUBMIT_MINUTES = {"contentrewards": 30}  # from the site's own FAQ
LIVE = ("open", "budget_left", "clippers")  # facts that change all the time without the rules changing
VOLATILE = re.compile(r"\$[\d.,]+[KkMm]?\s*(of|/)\s*\$[\d.,]+[KkMm]?.{0,8}\b(spent|used|left|remaining)\b|^launched\b.*\b(ago|today|yesterday)$"
                      r"|^[\d.,]+[KkMm]?\s+(clippers|creators|participants|members|submissions)\b|still up for grabs|^[\s$\d.,/%KkMm]+$"
                      r"|^(status:?\s*)?(paused|active|open|ended|closed|(not )?accepting clips)\.?$", re.I)


def fingerprint(body):
    """Identifies the rules in a brief. Counters such as money spent do not change it."""
    lines = [s for s in sentences(body) if not (VOLATILE.search(s) and len(s) < 90)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def save_brief(source_key, external_id, title, body, url=None, actor="Scout"):
    """Stores a campaign and its brief. A changed brief becomes a new version and is read again."""
    fp = fingerprint(body)
    with db.tx() as c:
        row = c.execute("INSERT INTO campaigns(source_key,external_id,url,title) VALUES(%s,%s,%s,%s) "
                        "ON CONFLICT(source_key,external_id) DO UPDATE SET url=excluded.url, title=excluded.title "
                        "RETURNING id,concat_ws(E'\\n\\n',nullif(linked,''),nullif(extra,'')) extra,(xmax=0) AS new", (source_key, external_id, url, title[:200])).fetchone()
        cid = row["id"]
        last = c.execute("SELECT * FROM briefs WHERE campaign_id=%s ORDER BY version DESC LIMIT 1", (cid,)).fetchone()
        if row["new"]:
            db.log(c, actor, "Added this campaign" if actor == "You" else "Found this campaign", cid)
        if last and last["fingerprint"] == fp:
            now = extract(body)
            facts = c.execute("SELECT facts FROM campaigns WHERE id=%s FOR UPDATE", (cid,)).fetchone()["facts"]
            if facts:  # empty until the first reading is done
                for k in LIVE:
                    if k in now:
                        facts[k] = now[k]["value"]
                    else:
                        facts.pop(k, None)
                c.execute("UPDATE campaigns SET facts=%s WHERE id=%s", (Jsonb(facts), cid))
                rejudge(c, cid)
            return cid
        b = c.execute("INSERT INTO briefs(campaign_id,version,body,extra,fingerprint) VALUES(%s,%s,%s,%s,%s) RETURNING id",
                      (cid, last["version"] + 1 if last else 1, body, row["extra"], fp)).fetchone()["id"]
        if last:
            db.log(c, actor, "The brief changed, so its rules are being read again", cid)
        jobs.enqueue(c, "read_brief", {"brief_id": b}, dedupe=f"read:{b}")
        return cid


def add_private_rules(cid, text):
    """Adds the rules a site shows only after joining. They are kept when the public page changes."""
    with db.tx() as c:
        row = c.execute("UPDATE campaigns SET extra=%s WHERE id=%s RETURNING id", (text, cid)).fetchone()
        if not row:
            return "That campaign no longer exists."
        db.log(c, "You", "Added the rules shown after joining", cid)
        _read_again(c, cid)


def set_linked_rules(c, cid, text):
    """Saves the rules read from the joined page. Anything the person typed is kept next to them."""
    if c.execute("UPDATE campaigns SET linked=%s WHERE id=%s AND linked<>%s RETURNING id", (text, cid, text)).fetchone():
        db.log(c, "Scout", "Read the rules shown after joining", cid)
        _read_again(c, cid)


def _read_again(c, cid):
    """A new version of the brief with the current private rules. Without a first version, the public page is still on its way."""
    b = c.execute("INSERT INTO briefs(campaign_id,version,body,extra,fingerprint) SELECT b.campaign_id,version+1,body,"
                  "concat_ws(E'\\n\\n',nullif(c.linked,''),nullif(c.extra,'')),fingerprint FROM briefs b JOIN campaigns c ON c.id=b.campaign_id "
                  "WHERE c.id=%s ORDER BY version DESC LIMIT 1 RETURNING id", (cid,)).fetchone()
    if b:
        jobs.enqueue(c, "read_brief", {"brief_id": b["id"]}, dedupe=f"read:{b['id']}")


def paste_brief(title, body, url=None, source_key="pasted"):
    return save_brief(source_key, "pasted-" + uuid.uuid4().hex, title, body, url, actor="You")


def read_brief(brief_id, client=None):
    with db.tx() as c:
        b = c.execute("SELECT b.*, c.source_key FROM briefs b JOIN campaigns c ON c.id=b.campaign_id WHERE b.id=%s", (brief_id,)).fetchone()
        if not b:
            return
        newest = c.execute("SELECT max(id) m FROM briefs WHERE campaign_id=%s", (b["campaign_id"],)).fetchone()["m"]
        if newest != brief_id:
            return  # a newer version is already queued
    full = b["body"] + ("\n\n" + b["extra"] if b["extra"] else "")
    reading = ai.read(full, client) if client or config.ai_available() else None
    facts, rules = reader.build(full, reading, SUBMIT_MINUTES.get(b["source_key"]), bool(b["extra"]))
    with db.tx() as c:
        c.execute("SELECT 1 FROM campaigns WHERE id=%s FOR UPDATE", (b["campaign_id"],))
        # keep earlier answers only when the question and the words behind it are the same
        old = {(r["label"], r["quote"], r["question"]): r["answer"] for r in c.execute(
            "SELECT r.* FROM rules r JOIN briefs b ON b.id=r.brief_id WHERE b.campaign_id=%s AND r.status='answered' "
            "AND r.key<>'meaning' ORDER BY r.id", (b["campaign_id"],))}
        c.execute("DELETE FROM rules WHERE brief_id=%s", (brief_id,))
        for r in rules:
            kept = old.get((r["label"], r["quote"], r["question"])) if r["status"] == "unclear" else None
            if kept and not reader.apply_answer(facts, r["key"], kept):
                r = {**r, "status": "answered", "answer": kept, "blocking": False}
            c.execute("INSERT INTO rules(brief_id,key,label,value,checked_by,quote,status,question,answer,blocking,before) "
                      "VALUES(%(b)s,%(key)s,%(label)s,%(value)s,%(checked_by)s,%(quote)s,%(status)s,%(question)s,%(answer)s,%(blocking)s,%(before)s)",
                      {"answer": None, **r, "b": brief_id})
        c.execute("UPDATE briefs SET read_by=%s WHERE id=%s", ("code and AI" if reading else "code only", brief_id))
        c.execute("UPDATE campaigns SET facts=%s WHERE id=%s", (Jsonb(facts), b["campaign_id"]))
        db.log(c, "Rule reader", f"Read the brief and wrote {len(rules)} rules", b["campaign_id"])
        rejudge(c, b["campaign_id"])
        transcribe.answers_changed(c, b["campaign_id"])
        clips.recheck(c, b["campaign_id"])
        downloads.collect(c, b["campaign_id"])


def current_rules(c, cid):
    return c.execute("SELECT * FROM rules WHERE brief_id=(SELECT max(id) FROM briefs WHERE campaign_id=%s) ORDER BY id", (cid,)).fetchall()


def rejudge(c, cid):
    row = c.execute("SELECT * FROM campaigns WHERE id=%s FOR UPDATE", (cid,)).fetchone()
    asked = [r for r in current_rules(c, cid) if r["blocking"]]
    to_join = any(r["before"] == "join" for r in asked)
    j = judge(row["facts"], db.settings(c), row["source_key"], len(asked))
    state = row["state"]
    if state in ("joined", "paused"):
        state = "paused" if row["facts"].get("open") is False or row["facts"].get("budget_left") == 0 else "joined"
    elif state != "declined":
        state = "skipped" if j["verdict"] == "skip" else "needs_answer" if to_join else "waiting"
    c.execute("UPDATE campaigns SET score=%s, verdict=%s, reasons=%s, state=%s, updated_at=now() WHERE id=%s",
              (j["score"], j["verdict"], Jsonb(j["reasons"]), state, cid))
    if state != row["state"]:
        desk.replan(c)  # a paused or closed campaign leaves the posting queue at once
        db.log(c, "Judge", f"{STATES[row['state']]} → {STATES[state]} (score {j['score']})", cid)


def answer_rule(rule_id, answer):
    """Saves the person's answer. Returns an error message or None."""
    answer = answer.strip()
    if not answer:
        return "Write an answer first."
    with db.tx() as c:
        r = c.execute("SELECT r.*, b.campaign_id FROM rules r JOIN briefs b ON b.id=r.brief_id WHERE r.id=%s", (rule_id,)).fetchone()
        if not r or not r["question"]:
            return "That question no longer exists."
        newest = c.execute("SELECT max(id) m FROM briefs WHERE campaign_id=%s", (r["campaign_id"],)).fetchone()["m"]
        if r["brief_id"] != newest:
            return "The brief has changed since you opened this page."
        facts = c.execute("SELECT facts FROM campaigns WHERE id=%s FOR UPDATE", (r["campaign_id"],)).fetchone()["facts"]
        if err := reader.apply_answer(facts, r["key"], answer):
            return err
        c.execute("UPDATE rules SET status='answered', answer=%s, blocking=false WHERE id=%s", (answer[:2000], rule_id))
        c.execute("UPDATE campaigns SET facts=%s WHERE id=%s", (Jsonb(facts), r["campaign_id"]))
        db.log(c, "You", f"Answered “{r['label']}”: {answer[:200]}", r["campaign_id"])
        rejudge(c, r["campaign_id"])
        transcribe.answers_changed(c, r["campaign_id"])
        clips.recheck(c, r["campaign_id"])


def decide(cid, action):
    """join, decline or reopen. Returns an error message or None."""
    with db.tx() as c:
        row = c.execute("SELECT * FROM campaigns WHERE id=%s FOR UPDATE", (cid,)).fetchone()
        if not row:
            return "That campaign no longer exists."
        if action == "join":
            if row["state"] != "waiting":
                return "Answer its open questions first." if row["state"] == "needs_answer" else "This campaign can't be joined now."
            c.execute("UPDATE campaigns SET state='joined', updated_at=now() WHERE id=%s", (cid,))
            db.log(c, "You", "Marked this campaign as joined", cid)
            downloads.collect(c, cid)
        elif action in ("test", "real") and row["state"] in ("joined", "paused"):
            c.execute("UPDATE campaigns SET no_post=%s WHERE id=%s", (action == "test", cid))
            db.log(c, "You", "Marked as testing only" if action == "test" else "Allowed posting", cid)
            desk.replan(c)
        elif action == "decline":
            c.execute("UPDATE campaigns SET state='declined', updated_at=now() WHERE id=%s", (cid,))
            desk.replan(c)
            db.log(c, "You", "Declined this campaign", cid)
        elif action == "reopen" and row["state"] == "declined":
            c.execute("UPDATE campaigns SET state='found' WHERE id=%s", (cid,))
            rejudge(c, cid)
        else:
            return "That isn't possible from here."
