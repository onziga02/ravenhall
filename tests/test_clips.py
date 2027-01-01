"""Finished clips: made with real FFmpeg, then checked. Broken clips must be caught."""
import subprocess
from types import SimpleNamespace as S

import pytest
from ravenhall import pipeline
from ravenhall.core import db
from ravenhall.media import moments, vault
from ravenhall.rules.extract import extract
from ravenhall.studio import captions, check, clips, post
from test_dashboard import H, me, web_client  # noqa: F401
from test_media import clip, one, place, rows, work  # noqa: F401

BRIEF = """Platforms: TikTok, Instagram
$2 per 1K views
Clips must be 10 to 20 seconds
Caption must say "Gym Daily"
Tag @gymdaily on Instagram only
Keep posts up for 30 days
Never say "guaranteed results"
Footage: https://example.com/f"""


@pytest.fixture
def made(place):
    with db.tx() as c:
        db.set_setting(c, "auto_clips", 1)
    cid = pipeline.paste_brief("Gym", BRIEF)
    work("main")
    pipeline.decide(cid, "join")
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    return cid


def answer(text="none"):
    for r in rows("SELECT r.id FROM rules r WHERE blocking OR key='meaning'"):
        pipeline.answer_rule(r["id"], text)
    work()


def clip_row():
    return one("SELECT * FROM clips ORDER BY id LIMIT 1")


def test_wording_rules_are_read():
    f = {k: v["value"] for k, v in extract(BRIEF + "\nUse caption\nGym Daily\nThe caption includes “Gym Daily”").items()}
    assert f["caption_words"] == ["Gym Daily"] and f["banned_words"] == ["guaranteed results"]
    assert f["tag_platforms"] == {"@gymdaily": ["Instagram"]} and f["keep_days"] == 30
    assert post.final("Hi", f, "TikTok") == "Hi\nGym Daily\n#ad"
    assert post.final("Gym Daily is on", f, "Instagram") == "Gym Daily is on\n@gymdaily #ad"


@pytest.mark.real
def test_clip_is_made_checked_and_approved(made, me):
    k = clip_row()
    assert k["state"] == "yours" and any("full brief" in r["note"] for r in k["checks"])  # nobody has read the other rules
    with db.tx() as c:
        c.execute("UPDATE rules SET blocking=true WHERE key='meaning'")
        clips.recheck(c, made)
    work()
    assert clip_row()["state"] == "questions"  # an unanswered rule never passes
    assert "questions" in clips.decide(k["id"], "approve")
    answer()
    k = clip_row()
    assert k["state"] == "passed", k["checks"]
    m = check.measure(clips.path_of(k["id"]))
    assert (m["width"], m["height"]) == (1080, 1920) and 10 <= m["seconds"] <= 20 and m["audio"]
    page = me.get(f"/clips/{k['id']}").text
    assert "Gym Daily" in page and "@gymdaily" in page and "I checked it" not in page
    assert me.get(f"/clips/{k['id']}/video?download=1").status_code == 303
    me.post(f"/clips/{k['id']}/approve", headers=H)
    assert clip_row()["state"] == "approved" and one("SELECT state FROM moments WHERE id=%s", k["moment_id"])["state"] == "approved"
    assert "attachment" in me.get(f"/clips/{k['id']}/video?download=1").headers["content-disposition"]
    assert me.get("/clips").status_code == me.get("/").status_code == 200


def test_written_rules_need_your_eyes(made):
    answer("Show the coach in every clip")
    k = clip_row()
    assert k["state"] == "yours" and any(r["status"] == "you" and "coach" in r["note"] for r in k["checks"])
    assert clips.decide(k["id"], "approve") is None


def test_changes_and_new_rules_are_checked_again(made):
    answer()
    k = clip_row()
    e = lambda **v: clips.edit(k["id"], **{**dict(hook="", caption="Hello", layout="fill", show_words=True, ad_on_screen=True, trim_start=0, trim_end=0, fixes=""), **v})
    assert e(caption="Real guaranteed results") is None
    work()
    assert clip_row()["state"] == "blocked"
    assert clips.decide(k["id"], "approve")
    assert e(trim_end=25) is None  # longer than the campaign allows, so it is held to the limit
    work()
    k2 = clip_row()
    assert k2["state"] == "passed" and k2["seconds"] <= 20 and k2["caption"] == "Hello"
    clips.decide(k["id"], "approve")
    with db.tx() as c:
        c.execute("UPDATE campaigns SET facts=facts||'{\"banned_words\":[\"hello\"]}'")
        clips.recheck(c, made)
    work()
    assert clip_row()["state"] == "blocked"  # approval falls when a rule changes


def test_looking_again_keeps_clips_and_removing_cleans_up(made):
    n = one("SELECT count(*) n FROM clips")["n"]
    fid = one("SELECT id FROM footage")["id"]
    moments.find(fid)
    assert one("SELECT count(*) n FROM clips")["n"] == n >= 1
    p = clips.path_of(clip_row()["id"])
    assert p.exists()
    vault.remove(fid)
    assert not p.exists() and not one("SELECT 1 x FROM clips")


def test_auto_clips_can_be_off(place):
    with db.tx() as c:
        db.set_setting(c, "auto_clips", 0)
    cid = pipeline.paste_brief("Gym", BRIEF)
    work("main")
    pipeline.decide(cid, "join")
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    assert not clip_row()
    moments.decide(one("SELECT id FROM moments")["id"], "approved")
    work()
    assert clip_row()["state"] == "yours"


@pytest.mark.parametrize("args,bad", [
    (["-f", "lavfi", "-i", "testsrc=s=1080x1920:r=10:d=12", "-f", "lavfi", "-i", "sine=d=12"], set()),
    (["-f", "lavfi", "-i", "testsrc=s=640x360:r=10:d=12", "-f", "lavfi", "-i", "sine=d=12"], {"Shape"}),
    (["-f", "lavfi", "-i", "testsrc=s=1080x1920:r=10:d=25", "-f", "lavfi", "-i", "sine=d=25"], {"Length"}),
    (["-f", "lavfi", "-i", "testsrc=s=1080x1920:r=10:d=12", "-f", "lavfi", "-i", "anullsrc=d=12"], {"Sound"}),
    (["-f", "lavfi", "-i", "color=black:s=1080x1920:r=10:d=12", "-f", "lavfi", "-i", "sine=d=12"], {"Picture"}),
])
def test_broken_files_are_caught(tmp_path, args, bad):
    p = tmp_path / "x.mp4"
    subprocess.run(["ffmpeg", "-v", "error", *args, "-shortest", "-c:v", "libx264", "-preset", "ultrafast", str(p)], check=True)
    got = check.file_checks(check.measure(p), {"length_min": 10, "length_max": 20})
    assert {r["label"] for r in got if r["status"] == "fail"} == bad


class Claude:
    """Answers each form with simulated text."""
    def __init__(self, result):
        self.result, self.beta = result, S(messages=self)

    def parse(self, output_format, messages, **_):
        if output_format is post.Text:
            out = post.Text(hook="Why you quit", caption="Small promises win. #gym")
        else:
            assert sum(b["type"] == "image" for b in messages[0]["content"]) >= 6
            out = check.Verdicts(verdicts=[check.Verdict(number=0, result=self.result, note="Seen")])
        return S(parsed_output=out, stop_reason="end_turn", usage=S(input_tokens=1, output_tokens=1))


@pytest.mark.parametrize("result,state", [("pass", "passed"), ("fail", "blocked"), ("unsure", "yours")])
def test_ai_checks_written_rules(made, result, state):
    answer("Show the coach in every clip")
    k = clip_row()
    with db.tx() as c:
        c.execute("UPDATE clips SET caption=NULL, state='making' WHERE id=%s", (k["id"],))
    ai = Claude(result)
    clips.make_clip(k["id"], ai)
    clips.check_clip(k["id"], ai)
    k = clip_row()
    assert k["state"] == state and k["hook"] == "Why you quit" and k["caption"] == "Small promises win."


def test_captions_follow_speech_and_resist_commands():
    words = [["modo", 0, .3], ["reps,", .3, .6], [r"{\b9}wow", .7, 1], ["later", 3, 3.4]]
    fixed = captions.fix(words, "modo reps = Modo Rips\nbroken line")
    assert fixed[0] == ["Modo Rips,", 0, .6]
    a = captions.build(fixed, 4, hook=r"{\p1}Hi\Nyou")
    assert r"{\b9}" not in a and r"{\p1}" not in a and r"\N" not in a and "Ad,,0,0,0,,Ad" in a
    assert [len(g) for g in captions.groups(fixed, 30)] == [2, 1]


def test_captions_are_real_and_not_repeated():
    w = lambda t: [[x, i, i + 1] for i, x in enumerate(t.split())]
    said = w("Here we go! That was the best one today. I can not believe it happened.")
    assert clips.spoken_caption(said, set()) == "That was the best one today."
    assert clips.spoken_caption(said, {"that was the best one today."}).startswith("I can not")
    assert clips.spoken_caption(w("Here we go!"), set()) == ""
    assert any(r["status"] == "fail" for r in check.rule_checks([], {}, "", ["TikTok"])[0])


def test_rules_about_the_post_wait_until_later():
    rule = lambda k, t: dict(key=k, label="You must", value=t, answer=None, blocking=False, question=None)
    out, judge = check.rule_checks([rule("dos0", "Keep the post up for 30 days"), rule("donts0", "Hide your likes"), rule("dos1", "Tag the client"),
                                    rule("dos2", "Show a card rip in every clip")], {"tags": ["@x"]}, "Hi", ["TikTok"])
    assert [r["status"] for r in out] == ["later", "later"] and [j["told"] for j in judge] == ["Show a card rip in every clip"]
