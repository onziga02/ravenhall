"""Google's free AI (the Gemini API). Same questions and forms as Claude, kept inside the free daily allowance.

On the free tier Google may use what it is sent to improve its products, and people there may read it."""
import time
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta

import httpx
from pydantic import ValidationError

from ..core import config, db, jobs

API = "https://generativelanguage.googleapis.com/v1beta/models"
# requests a minute and a day. Counted here too, so a key with billing switched on can't run up a large bill.
LIMITS = {config.GOOGLE_LIGHT: (15, config.GOOGLE_LIGHT_A_DAY), config.GOOGLE_STRONG: (5, config.GOOGLE_STRONG_A_DAY)}
STRONG = {"check clip", "try the checker"}  # a mistake here could get a post rejected, so it gets the better model
DAY = "at >= date_trunc('day', now() AT TIME ZONE 'America/Los_Angeles') AT TIME ZONE 'America/Los_Angeles'"  # when Google starts a new day


def http():
    return httpx.Client(timeout=httpx.Timeout(240, connect=15))


def used_today(c, model):
    return c.execute(f"SELECT count(*) n FROM ai_usage WHERE model=%s AND {DAY}", (model,)).fetchone()["n"]


def minutes_to_reset():
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    end = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((end.timestamp() - now.timestamp()) // 60) + 5


def out_for_today():
    left = minutes_to_reset()
    return jobs.Later(f"Google's free AI is used up for today. It carries on in about {max(1, round(left / 60))} hours.", left)


def reserve(purpose, model):
    """Takes one request from today's allowance, waiting for room in the current minute."""
    per_minute, per_day = LIMITS[model]
    while True:
        with db.tx() as c:
            c.execute("SELECT pg_advisory_xact_lock(7202)")  # both workers share the allowance
            if used_today(c, model) >= per_day:
                raise out_for_today()
            r = c.execute("SELECT count(*) n, extract(epoch FROM min(at)+interval '61 seconds'-now())::float wait FROM ai_usage WHERE model=%s AND at>now()-interval '61 seconds'", (model,)).fetchone()
            if r["n"] < per_minute:
                return c.execute("INSERT INTO ai_usage(purpose,cost_usd,model) VALUES(%s,0,%s) RETURNING id", (purpose, model)).fetchone()["id"]
        time.sleep(max(1, r["wait"]))


def release(use):
    with db.tx() as c:
        c.execute("DELETE FROM ai_usage WHERE id=%s", (use,))


def parts(content):
    if isinstance(content, str):
        return [{"text": content}]
    return [{"text": b["text"]} if b["type"] == "text" else {"inlineData": {"mimeType": b["source"]["media_type"], "data": b["source"]["data"]}} for b in content]


def trouble(r):
    """Turns an error reply into what the queue should do next."""
    try:
        e = r.json()["error"]
    except (ValueError, KeyError, TypeError):
        e = {}
    details = [d for d in e.get("details", []) if isinstance(d, dict)]
    if r.status_code == 429:
        if any("PerDay" in v.get("quotaId", "") for d in details for v in d.get("violations", [])):
            return out_for_today()
        return jobs.Later("Google's free AI is busy. It tries again soon.", 10)
    if r.status_code >= 500:
        return jobs.Later("Google's AI isn't answering. It tries again soon.", 10)
    if r.status_code in (401, 403) or any(d.get("reason") == "API_KEY_INVALID" for d in details):
        return jobs.GiveUp("Google rejected the key. Make a new one and save it on the Autopilot page.")
    if r.status_code == 404:
        return jobs.GiveUp("Google no longer offers this AI model, so RAVENHALL needs an update.")
    return jobs.GiveUp(f"Google refused the request: {str(e.get('message', r.status_code))[:200]}")


def test_key(key, client=None):
    """Asks for the model's details, which uses none of the allowance. Returns a problem in words, or None."""
    try:
        with client or http() as h:
            r = h.get(f"{API}/{config.GOOGLE_STRONG}", headers={"x-goog-api-key": key}, timeout=15)
    except httpx.HTTPError:
        return None  # can't tell, so it is found out at the first question
    return None if r.status_code == 200 or r.status_code == 429 or r.status_code >= 500 else str(trouble(r))


def ask(purpose, system, content, form, key, client=None):
    model = config.GOOGLE_STRONG if purpose in STRONG else config.GOOGLE_LIGHT
    use = reserve(purpose, model)
    body = dict(systemInstruction={"parts": [{"text": system}]}, contents=[{"role": "user", "parts": parts(content)}],
                generationConfig=dict(responseMimeType="application/json", responseJsonSchema=form.model_json_schema(), maxOutputTokens=32768))
    try:
        if client:
            r = client.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": key}, json=body)
        else:
            with http() as h:
                r = h.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": key}, json=body)
    except httpx.HTTPError as e:  # it may have been counted, so it stays counted
        raise jobs.Later("Google's AI couldn't be reached. It tries again soon.", 10) from e
    if r.status_code != 200:
        release(use)
        raise trouble(r)
    reply = (r.json().get("candidates") or [{}])[0]
    if reply.get("finishReason") != "STOP":
        raise RuntimeError(f"The AI gave no usable answer ({reply.get('finishReason', 'blocked')}).")
    text = "".join(p.get("text", "") for p in reply.get("content", {}).get("parts", []) if not p.get("thought"))
    try:
        return form.model_validate_json(text)
    except ValidationError as e:
        raise RuntimeError("The AI reply was incomplete.") from e
