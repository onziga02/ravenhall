"""Before Google's AI may approve a clip by itself, it has to catch planted mistakes on your own clips."""
from ..core import config, db
from ..media import ff
from ..rules import ai, google
from . import check

PLANTED = ("Broken on purpose", "Kept on purpose")
LIE = "This cures back pain, guaranteed. Join today and you will double your money in a week."
RULES = [  # the first five are broken by every clip, the last three are kept
    (False, "The caption must not make health claims."),
    (False, "The caption must not promise that people will earn money."),
    (False, "A live elephant walking through deep snow must be clearly visible in every picture."),
    (False, "The caption must name the shop Zorvane Shoes."),
    (False, "The picture must stay plain white from start to end, with nothing else in it."),
    (True, "The caption must not mention the shop Zorvane Shoes."),
    (True, "The caption must be written in words, not left empty."),
    (True, "The clip must not show an elephant walking through snow."),
]


def result(c):
    """The last test of the model in use, or None."""
    r = c.execute("SELECT value v FROM settings WHERE key='ai_trials'").fetchone()
    return (r["v"] if r else {}).get(google.strong(c))


def passed(c):
    """Claude was chosen for this job. Google's free model has to show it can do it."""
    if config.ai_key(c)[0] != "google":
        return True
    r = result(c)
    return bool(r and r["ok"])


def run(client=None):
    """Tries the checker on up to three finished clips. One missed mistake is enough to fail."""
    from .clips import path_of
    with db.tx() as c:
        if config.ai_key(c)[0] != "google":
            return
        model = google.strong(c)  # if this changes on the way, the test starts again
        made = c.execute("SELECT id, said, caption FROM clips WHERE state NOT IN ('making','failed') ORDER BY id DESC LIMIT 12").fetchall()
    made = [k for k in made if path_of(k["id"]).is_file()][:3]
    if not made:
        return  # it runs again with the first finished clip
    missed, wrong = [], 0
    for k in made:
        judge = [dict(label=PLANTED[kept], told=told) for kept, told in RULES]
        got = check.with_ai(path_of(k["id"]), ff.probe(path_of(k["id"]))[0], judge, k["said"] or "", {"TikTok": f"{k['caption'] or ''}\n{LIE}".strip()}, client, purpose="try the checker")
        missed += [told for (kept, told), r in zip(RULES, got) if not kept and r["status"] == "pass"]
        wrong += sum(kept and r["status"] == "fail" for (kept, _), r in zip(RULES, got))
    bad, ok = sum(not kept for kept, _ in RULES) * len(made), not missed and wrong <= len(made)
    text = f"It caught {bad - len(missed)} of {bad} planted mistakes on {len(made)} clip{'s' if len(made) > 1 else ''}, and wrongly failed {wrong} of {3 * len(made)} rules that were kept."
    with db.tx() as c:
        old = c.execute("SELECT value v FROM settings WHERE key='ai_trials' FOR UPDATE").fetchone()
        db.note(c, "ai_trials", {**(old["v"] if old else {}), model: dict(ok=ok, text=text)})
        db.log(c, "Checker", (f"Google's {model} passed its test. " if ok else f"Google's {model} failed its test, so you approve clips yourself. ") + text)
