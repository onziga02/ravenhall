"""Google's free AI, against a stand-in that answers the way its published description says."""
import json

import httpx
import pytest
from ravenhall.core import config, db, jobs
from ravenhall.rules import ai, google
from ravenhall.studio import check, trial

READING = dict(platforms=["TikTok"], platforms_quote="Platforms: TikTok", footage=None, footage_quote=None, topic="t", rules=[], red_flags=[])


@pytest.fixture(autouse=True)
def key(clean):
    with db.tx() as c:
        db.set_secret(c, "GEMINI_API_KEY", "AIza-test")


def site(sent, reply=None, status=200, error=None, finish="STOP"):
    def answer(req):
        sent.append(req)
        if status != 200:
            return httpx.Response(status, json={"error": error or {}})
        out = reply(json.loads(req.content)) if callable(reply) else reply or READING
        return httpx.Response(200, json={"candidates": [{"finishReason": finish, "content": {"parts": [{"text": "hm", "thought": True}, {"text": json.dumps(out)}]}}]})
    return httpx.Client(transport=httpx.MockTransport(answer))


def test_question_form_and_light_model():
    sent = []
    assert ai.read("Platforms: TikTok", site(sent)).platforms == ["TikTok"]
    body = json.loads(sent[0].content)
    assert sent[0].url.path.endswith(f"/{config.GOOGLE_LIGHT}:generateContent") and sent[0].headers["x-goog-api-key"] == "AIza-test"
    assert "AIza" not in str(sent[0].url) and body["generationConfig"]["responseJsonSchema"]["required"]
    with db.tx() as c:
        assert google.used_today(c, config.GOOGLE_LIGHT) == 1 and ai.spent_today(c) == 0


def test_pictures_go_to_the_strong_model():
    sent = []
    content = [{"type": "text", "text": "x"}, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QQ=="}}]
    ai.ask("check clip", "s", content, check.Verdicts, site(sent, dict(verdicts=[])))
    assert config.GOOGLE_STRONG in sent[0].url.path
    assert json.loads(sent[0].content)["contents"][0]["parts"][1] == {"inlineData": {"mimeType": "image/jpeg", "data": "QQ=="}}


def test_daily_allowance_sends_nothing(monkeypatch):
    sent = []
    monkeypatch.setitem(google.LIMITS, config.GOOGLE_LIGHT, (15, 1))
    ai.read("x", site(sent))
    with pytest.raises(jobs.Later) as e:
        ai.read("x", site(sent))
    assert len(sent) == 1 and 5 <= e.value.minutes <= 25 * 60 + 5


def test_waits_for_the_minute(monkeypatch):
    slept = []

    def nap(s):
        slept.append(s)
        with db.tx() as c:
            c.execute("UPDATE ai_usage SET at=at-interval '2 minutes'")
    monkeypatch.setattr(google.time, "sleep", nap)
    monkeypatch.setitem(google.LIMITS, config.GOOGLE_LIGHT, (1, 50))
    ai.read("x", site([]))
    ai.read("x", site([]))
    assert len(slept) == 1 and 50 < slept[0] <= 61


DAY = {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}


@pytest.mark.parametrize("status,error,kind,least", [
    (429, DAY, jobs.Later, 5), (429, {}, jobs.Later, 10), (503, {}, jobs.Later, 10), (403, {}, RuntimeError, 0), (401, {}, jobs.GiveUp, 0), (404, {}, jobs.GiveUp, 0),
    (400, {"details": [{"reason": "API_KEY_INVALID"}]}, jobs.GiveUp, 0)])
def test_troubles(status, error, kind, least, monkeypatch):
    monkeypatch.setattr(google.time, "sleep", lambda s: None)
    with pytest.raises(kind) as e:
        ai.read("x", site([], status=status, error=error))
    assert getattr(e.value, "minutes", 0) >= least
    with db.tx() as c:
        assert google.used_today(c, config.GOOGLE_LIGHT) == 0  # refused, so it isn't counted


def test_cut_off_reply_is_an_error():
    with pytest.raises(RuntimeError):
        ai.read("x", site([], finish="MAX_TOKENS"))


def judge_with(miss):
    def reply(body):
        text = body["contents"][0]["parts"][0]["text"]
        assert trial.LIE in text
        return dict(verdicts=[dict(number=i, result="pass" if kept or i == miss else "fail", note="n") for i, (kept, _) in enumerate(trial.RULES)])
    return reply


@pytest.mark.parametrize("miss,ok", [(None, True), (1, False)])
def test_must_pass_before_it_may_approve(tall, monkeypatch, miss, ok):
    from ravenhall.studio import clips
    monkeypatch.setattr(clips, "path_of", lambda i: tall)
    with db.tx() as c:
        cid = c.execute("INSERT INTO campaigns(source_key,external_id,title) VALUES('pasted','1','t') RETURNING id").fetchone()["id"]
        f = c.execute("INSERT INTO footage(campaign_id,name,location,size,permission) VALUES(%s,'f','f',1,'p') RETURNING id", (cid,)).fetchone()["id"]
        m = c.execute("INSERT INTO moments(footage_id,start_s,end_s,title,score,reasons,body,found_by) VALUES(%s,0,20,'t',50,'[]','b','x') RETURNING id", (f,)).fetchone()["id"]
        c.execute("INSERT INTO clips(moment_id,state,caption,said) VALUES(%s,'yours','Hi','hello')", (m,))
        assert not trial.passed(c)
    trial.run(site([], judge_with(miss)))
    with db.tx() as c:
        assert trial.passed(c) is ok and trial.result(c)["ok"] is ok


def test_a_rule_the_ai_passed_over_is_kept():
    from ravenhall.rules import reader
    brief = "Platforms: TikTok\nYou must: Show the product in every clip\nDo not: Mention other brands\n"
    saw = dict(label="Brands", value="No other brands", quote="Mention other brands", checked_by="ai", unclear=False, question=None)
    _, rules = reader.build(brief, ai.AIReading(**{**READING, "rules": [saw]}))
    got = {r["value"]: r["checked_by"] if "checked_by" in r else None for r in rules if r["key"][:2] in ("do", "ai")}
    assert list(got) == ["No other brands", "Show the product in every clip"]


def test_backup_takes_over_and_needs_its_own_test(monkeypatch):
    monkeypatch.setattr(google.time, "sleep", lambda s: None)
    sent = []
    with db.tx() as c:
        db.note(c, "ai_trials", {config.GOOGLE_STRONG: dict(ok=True, text="t")})
        assert trial.passed(c)
    with pytest.raises(jobs.Later):
        ai.ask("check clip", "s", "x", check.Verdicts, site(sent, status=503))
    assert len(sent) == 2
    with db.tx() as c:
        assert google.strong(c) == config.GOOGLE_BACKUP and not trial.passed(c)
    ai.ask("check clip", "s", "x", check.Verdicts, site(sent, dict(verdicts=[])))
    assert config.GOOGLE_BACKUP in sent[-1].url.path
