"""Turns a moment into a finished clip: cut, reframe, caption, label, then check."""
import tempfile
from pathlib import Path

from psycopg.types.json import Jsonb

from ..core import config, db, jobs
from ..media import ff, moments, vault
from ..publishing import desk
from . import captions, check, post, trial

STATES = {"making": "Being made", "checking": "Being checked", "passed": "Passed every check", "yours": "Needs your eyes", "questions": "Waiting for your answers",
          "blocked": "Breaks a rule", "failed": "Could not be made", "approved": "Approved", "rejected": "Rejected"}
DONE = ("passed", "yours", "questions", "blocked", "approved")
ONE = ("SELECT k.*, m.start_s, m.end_s, m.title, m.body, m.found_by, m.footage_id, f.campaign_id, f.location, f.size, f.duration source_s, f.name, c.facts, c.state cstate, c.title campaign "
       "FROM clips k JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id JOIN campaigns c ON c.id=f.campaign_id ")


def path_of(clip_id) -> Path:
    return config.DATA_DIR / "clips" / f"{int(clip_id)}.mp4"


def get(c, clip_id):
    return c.execute(ONE + "WHERE k.id=%s", (clip_id,)).fetchone()


def create(c, moment_id):
    new = c.execute("INSERT INTO clips(moment_id) VALUES(%s) ON CONFLICT DO NOTHING RETURNING id", (moment_id,)).fetchone()
    if new:
        queue(c, new["id"])


def queue(c, clip_id):
    c.execute("UPDATE clips SET state='making', error=NULL, checks='[]' WHERE id=%s", (clip_id,))
    jobs.enqueue(c, "make_clip", {"clip_id": clip_id}, dedupe=f"clip:{clip_id}", lane="media")


def start_best(c, footage_id):
    """Makes clips from the strongest moments without being asked. The number is a setting; 0 turns it off."""
    want = db.settings(c)["auto_clips"]
    have = c.execute("SELECT count(*) n FROM clips k JOIN moments m ON m.id=k.moment_id WHERE m.footage_id=%s", (footage_id,)).fetchone()["n"]
    for m in c.execute("SELECT id FROM moments WHERE footage_id=%s AND state='suggested' AND score>=50 AND id NOT IN (SELECT moment_id FROM clips) "
                       "ORDER BY score DESC, start_s LIMIT %s", (footage_id, max(0, want - have))).fetchall():
        create(c, m["id"])


def span(k):
    """Start and end in the source video: the moment, your trims, and never outside the campaign's length."""
    start = min(max(0.0, k["start_s"] + k["trim_start"]), max(0.0, k["source_s"] - 1))
    end = min(k["source_s"], max(k["end_s"] + k["trim_end"], start + 1))
    lo, hi = k["facts"].get("length_min"), k["facts"].get("length_max")
    if lo and end - start < lo + 0.1:
        end = min(k["source_s"], start + lo + 0.1)
    if hi and end - start > hi - 0.1:
        end = start + hi - 0.1
    return start, end


def words_in(c, k, start, end):
    words = [w for r in c.execute("SELECT words FROM segments WHERE footage_id=%s AND end_s>%s AND start_s<%s ORDER BY start_s", (k["footage_id"], start, end)) for w in r["words"]]
    return captions.fix([[w, max(0, a - start), min(b, end) - start] for w, a, b in words if a >= start - 0.05 and a < end - 0.05], k["fixes"])


def spoken_caption(words, used):
    """The first real sentence in the clip that no other clip of this campaign uses, or nothing."""
    return next((s["text"][:200] for s in moments.sentences(words) if len(s["text"].split()) >= 5 and s["text"].lower() not in used), "")


def make_clip(clip_id, client=None):
    from ..pipeline import current_rules
    with db.tx() as c:
        k = get(c, clip_id)
        if not k or k["state"] != "making":
            return
        if k["cstate"] != "joined":
            raise jobs.GiveUp("This campaign isn't active, so its clips are not being made.")
        start, end = span(k)
        words = words_in(c, k, start, end)
        rules = current_rules(c, k["campaign_id"])
        used = {r["caption"].lower() for r in c.execute("SELECT k.caption FROM clips k JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id "
                                                        "WHERE f.campaign_id=%s AND k.id<>%s AND k.caption IS NOT NULL", (k["campaign_id"], clip_id))}
    said = " ".join(w[0] for w in words)
    if k["caption"] is None:  # the first time; later versions keep your text
        if client or config.ai_available():
            k["hook"], k["caption"] = post.write(said, rules, client)
        else:
            k["hook"], k["caption"] = "", spoken_caption(words, used)
    dst = path_of(clip_id)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        ass = Path(tmp) / "text.ass"
        ass.write_text(captions.build(words, end - start, k["hook"], k["ad_on_screen"], k["show_words"]), encoding="utf-8")
        ff.vertical(vault.source(k), dst, start, end, ass, k["layout"])
    with db.tx() as c:
        # if you changed the clip while it was being made, the newer version is made next
        if c.execute("UPDATE clips SET state='checking', hook=%s, caption=%s, said=%s WHERE id=%s AND version=%s RETURNING 1",
                     (k["hook"], k["caption"], said, clip_id, k["version"])).fetchone():
            jobs.enqueue(c, "check_clip", {"clip_id": clip_id}, dedupe=f"check-clip:{clip_id}", lane="media")
        elif c.execute("SELECT 1 FROM clips WHERE id=%s", (clip_id,)).fetchone():
            raise jobs.Later("The clip changed while it was being made.", 0)
        else:
            dst.unlink(missing_ok=True)


def platforms(c, facts):
    mine = db.settings(c)["platforms"]
    from ..autopilot import pilot
    if pilot.ready(c):  # only accounts it can post to
        mine = [p for p in mine if p in pilot.linked(c)["linked"]]
    return [p for p in mine if p in facts.get("platforms", [])]


def check_clip(clip_id, client=None):
    from ..autopilot import pilot
    from ..pipeline import current_rules
    with db.tx() as c:
        k = get(c, clip_id)
        if not k or k["state"] in ("making", "failed", "rejected"):
            return
        rules, on = current_rules(c, k["campaign_id"]), platforms(c, k["facts"])
        auto = pilot.may_approve(c, k)
        tried = not auto or trial.passed(c) or trial.result(c)
    if not tried:
        trial.run(client)
    if auto:
        with db.tx() as c:
            auto = trial.passed(c)
    path = path_of(clip_id)
    if not path.is_file():
        raise jobs.GiveUp("The finished clip is missing. Make it again.")
    m = check.measure(path)
    results = check.file_checks(m, k["facts"])
    found, judge = check.rule_checks(rules, k["facts"], k["caption"], on)
    results += found + check.banned(k["facts"], k["said"], k["caption"], k["hook"]) + check.language(k["said"])
    if auto:
        judge = judge + pilot.EXTRA
    if judge and (client or config.ai_available()):
        results += check.with_ai(path, m["seconds"], judge, k["said"], {p: post.final(k["caption"], k["facts"], p) for p in on}, client)
    else:
        results += [check.res(j["label"], "you", j["told"]) for j in judge]
    state = check.verdict(results)
    with db.tx() as c:
        now = c.execute("SELECT state,version FROM clips WHERE id=%s FOR UPDATE", (clip_id,)).fetchone()
        if not now or now["version"] != k["version"] or now["state"] in ("making", "rejected"):
            return
        if now["state"] == "approved" and state in ("passed", "yours"):
            state = "approved"  # a new check never undoes your approval unless something is now wrong
        elif now["state"] == "approved":
            db.log(c, "Checker", f"An approved clip no longer passes: {k['title']}", k["campaign_id"])
        c.execute("UPDATE clips SET state=%s, checks=%s, seconds=%s WHERE id=%s", (state, Jsonb(results), m["seconds"], clip_id))
        if now["state"] == "approved":
            desk.replan(c)
        elif auto and state in ("yours", "blocked"):
            pilot.another(c, k["footage_id"])
    if auto and state == "passed":  # every rule passed, each one checked by code or AI
        decide(clip_id, "approve", "Autopilot")


def recheck(c, campaign_id):
    """Called when a campaign's rules or answers change."""
    for r in c.execute("SELECT k.id FROM clips k JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id WHERE f.campaign_id=%s AND k.state=ANY(%s)",
                       (campaign_id, list(DONE))).fetchall():
        jobs.enqueue(c, "check_clip", {"clip_id": r["id"]}, dedupe=f"check-clip:{r['id']}", lane="media")


def edit(clip_id, hook, caption, layout, show_words, ad_on_screen, trim_start, trim_end, fixes):
    """Saves your changes and makes the clip again. Returns an error message or None."""
    if layout not in ("fit", "fill") or not -30 <= trim_start <= 30 or not -30 <= trim_end <= 30:
        return "Check the trims: use up to 30 seconds either way."
    if not caption.strip():
        return "Write a caption first."
    with db.tx() as c:
        if desk.is_posted(c, clip_id):
            return "This clip is already posted, so it can't be changed."
        if not c.execute("UPDATE clips SET hook=%s, caption=%s, layout=%s, show_words=%s, ad_on_screen=%s, trim_start=%s, trim_end=%s, fixes=%s, version=version+1 WHERE id=%s AND state<>'rejected' RETURNING 1",
                         (hook.strip()[:120], caption.strip()[:3000], layout, show_words, ad_on_screen, trim_start, trim_end, fixes.strip()[:2000], clip_id)).fetchone():
            return "That clip can't be changed now."
        queue(c, clip_id)
        desk.replan(c)


def decide(clip_id, action, actor="You"):
    """approve, reject or again. Returns an error message or None."""
    with db.tx() as c:
        k = c.execute("SELECT k.*, m.title, f.campaign_id FROM clips k JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id WHERE k.id=%s FOR UPDATE OF k", (clip_id,)).fetchone()
        if not k:
            return "That clip no longer exists."
        if action == "approve":
            if k["state"] not in ("passed", "yours"):
                return "Answer the campaign's questions first." if k["state"] == "questions" else "This clip can't be approved yet."
            c.execute("UPDATE clips SET state='approved' WHERE id=%s", (clip_id,))
            c.execute("UPDATE moments SET state='approved' WHERE id=%s", (k["moment_id"],))
            db.log(c, actor, f"Approved a clip: {k['title']}", k["campaign_id"])
            desk.add(c, clip_id)
        elif desk.is_posted(c, clip_id):
            return "This clip is already posted, so it stays on record."
        elif action == "reject":
            desk.drop(c, clip_id)
            c.execute("UPDATE clips SET state='rejected', version=version+1 WHERE id=%s", (clip_id,))
            c.execute("UPDATE moments SET state='rejected' WHERE id=%s", (k["moment_id"],))
            db.log(c, "You", f"Rejected a clip: {k['title']}", k["campaign_id"])
        elif action == "again":
            c.execute("UPDATE clips SET version=version+1 WHERE id=%s", (clip_id,))
            c.execute("UPDATE moments SET state='suggested' WHERE id=%s AND state='rejected'", (k["moment_id"],))
            queue(c, clip_id)
        else:
            return "That isn't possible."
