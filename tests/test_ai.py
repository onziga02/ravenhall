"""Checks the real Claude library sends a valid request and that we handle each kind of reply."""
import json

import anthropic
import httpx2
import pytest
from ravenhall.core import db, jobs
from ravenhall.rules import ai

REPLY = dict(platforms=["TikTok"], platforms_quote="Platforms: TikTok", footage=None, footage_quote=None, topic="t", rules=[], red_flags=[])


def client(sent, stop="end_turn", status=200):
    def reply(req):
        sent.append((json.loads(req.content), req.headers))
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "authentication_error", "message": "bad"}})
        return httpx2.Response(200, json=dict(id="m", type="message", role="assistant", model=ai.config.AI_MODEL, stop_reason=stop, stop_sequence=None,
                               content=[dict(type="text", text=json.dumps(REPLY))] if stop == "end_turn" else [], usage=dict(input_tokens=1000, output_tokens=100)))
    return anthropic.Anthropic(api_key="k", max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(reply)))


def test_request_and_cost():
    sent = []
    r = ai.read("Platforms: TikTok", client(sent))
    assert r.platforms == ["TikTok"]
    body, headers = sent[0]
    assert body["model"] == "claude-opus-5-6" and body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema" and "tools" not in body
    assert body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    with db.tx() as c:
        assert ai.spent_today(c) == pytest.approx(0.006)


def test_refusal_is_an_error():
    with pytest.raises(RuntimeError):
        ai.read("x", client([], stop="refusal"))


def test_bad_key_does_not_retry():
    with pytest.raises(jobs.GiveUp):
        ai.read("x", client([], status=401))


def test_daily_limit_sends_nothing():
    sent = []
    with db.tx() as c:
        db.set_setting(c, "ai_daily_limit_usd", 0)
    with pytest.raises(jobs.Later):
        ai.read("x", client(sent))
    assert not sent
