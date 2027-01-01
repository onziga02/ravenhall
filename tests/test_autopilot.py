"""The autopilot, against stand-ins for Content Rewards and Zernio. Nothing real is ever contacted."""
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from ravenhall.autopilot import pilot, poster, rewards
from ravenhall.rules import google
from ravenhall.core import db, jobs
from ravenhall.media import moments  # noqa: F401
from ravenhall.publishing import desk
from ravenhall.studio import check, clips
from test_dashboard import H, me, web_client  # noqa: F401
from test_desk import TT, approved
from test_media import one, rows

EXT = "20d56579-a0c2-46dd-96d3-3f68df810602"
FORM = {"properties": {"campaign": {}, "url": {}, "idempotency_key": {}, "intent": {}}, "required": ["campaign", "url", "idempotency_key", "intent"]}


class Site:
    """Content Rewards' sign-in and creator service."""
    def __init__(self):
        self.subs, self.pays, self.camps, self.sent, self.refuse, self.refreshes = [], [], [{"id": "cmp_1", "title": "Gym", "status": "active"}], [], None, 0

    def __call__(self, req):
        if req.url.path.endswith("/register"):
            return httpx.Response(201, json={"client_id": "app1"})
        if req.url.path.endswith("/token"):
            self.refreshes += 1
            self.form = parse_qs(req.content.decode())
            return httpx.Response(200, json=dict(access_token=f"a{self.refreshes}", refresh_token=f"r{self.refreshes}", scope=rewards.SCOPE, expires_in=600))
        b = json.loads(req.content)
        if "id" not in b:
            return httpx.Response(202)
        ok = lambda r: httpx.Response(200, json={"jsonrpc": "2.0", "id": b["id"], "result": r})
        if b["method"] != "tools/call":
            return ok({"tools": [{"name": "create_my_submission", "inputSchema": FORM}]})
        name, args = b["params"]["name"], b["params"]["arguments"]
        if name == "create_my_submission":
            self.sent.append(args)
            if self.refuse:
                return ok({"isError": True, "structuredContent": {"code": self.refuse, "detail": "No"}})
            return ok({"structuredContent": {"id": "sub_1", "status": "pending"}})
        data = {"list_my_campaigns": self.camps, "list_my_submissions": self.subs, "list_my_payouts": self.pays}[name]
        # sent as an event stream, which the service may also do
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text="event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": b["id"], "result": {"structuredContent": {"data": data, "has_more": False}}}) + "\n\n")

    def http(self):
        return httpx.Client(transport=httpx.MockTransport(self))


class Poster:
    """Zernio, as its published description has it."""
    def __init__(self, up=201, leg=None):
        self.up, self.leg, self.got, self.files = up, leg, [], 0

    def __call__(self, req):
        path = req.url.path
        if req.url.host != "api.zernio.com":
            assert "authorization" not in req.headers and req.content  # the key must not go to the storage
            self.files += 1
            return httpx.Response(200)
        assert req.headers["authorization"] == "Bearer k"
        if path.endswith("/media/uploads"):
            return httpx.Response(201, json=dict(id="u1", uploadUrl="https://store.example/x?sig=1", url="https://media.zernio.com/temp/x.mp4", expiresIn=3600))
        if path.endswith("/media/uploads/u1/complete"):
            return httpx.Response(200, json=dict(id="u1", url="https://media.zernio.com/x.mp4", status="completed"))
        if req.method == "POST":
            self.got.append((json.loads(req.content), req.headers))
            return httpx.Response(self.up, json=dict(id="p1") if self.up < 300 else dict(error=dict(code="bad", message="Bad video")))
        assert req.url.params["externalId"]
        return httpx.Response(200, json=dict(data=[dict(id="p1", platforms=[dict(platform="tiktok", **self.leg)])] if self.leg else []))

    def http(self):
        return httpx.Client(base_url=poster.API, transport=httpx.MockTransport(self))


def live(url=TT):
    return dict(status="published", platformPostUrl=url)


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def joined(site, tmp_path, monkeypatch):
    """Everything connected, one approved clip, ready for TikTok."""
    monkeypatch.setattr(clips.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(desk, "refresh", lambda c, r: None)
    cid, [kid] = approved()
    clips.path_of(kid).parent.mkdir(exist_ok=True)
    clips.path_of(kid).write_bytes(b"video")
    with db.tx() as c:
        c.execute("UPDATE campaigns SET source_key='contentrewards', external_id=%s", (EXT,))
        connect(c)
        c.execute("DELETE FROM posts WHERE platform<>'TikTok'")
        c.execute("DELETE FROM jobs")
    rewards.sync(site.http())
    return one("SELECT id FROM posts")["id"]


def connect(c):
    db.set_secret(c, "ANTHROPIC_API_KEY", "sk-ant-x")
    db.set_secret(c, "ZERNIO_API_KEY", "k")
    db.set_setting(c, "autopilot_on", True)
    db.note(c, "poster", dict(user={"TikTok": "a1"}, linked=["TikTok"]))
    db.set_secret(c, "rewards", json.dumps(dict(client_id="app1", access="a", refresh="r0", scope=rewards.SCOPE, expires=time.time() + 500)))


def post(pid):
    return one("SELECT * FROM posts WHERE id=%s", pid)


def test_sign_in_once(site):
    url = rewards.start(site.http())
    q = parse_qs(urlsplit(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["resource"] == [rewards.MCP] and q["redirect_uri"] == [rewards.BACK]
    assert "expired" in rewards.finish("c", "wrong", site.http())
    state = parse_qs(urlsplit(rewards.start(site.http())).query)["state"][0]
    assert rewards.finish("c", state, site.http()) is None
    assert "expired" in rewards.finish("c", state, site.http())  # the code for coming back works once
    with db.tx() as c:
        assert rewards.connected(c)
        s = rewards._load(c) | {"expires": 0}
        db.set_secret(c, "rewards", json.dumps(s))
    assert rewards.token(site.http()) == "a2" and site.form["refresh_token"] == ["r1"]


def test_an_ended_sign_in_is_noticed(site):
    with db.tx() as c:
        connect(c)
        db.set_secret(c, "rewards", json.dumps(dict(client_id="a", refresh="old", scope=rewards.SCOPE, expires=0)))
    with pytest.raises(rewards.SignedOut):
        rewards.token(httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400))))
    with db.tx() as c:
        assert not rewards.connected(c) and not pilot.ready(c)


def test_posts_then_submits(joined, site):
    pilot.tick()
    assert [r["kind"] for r in rows("SELECT kind FROM jobs")] == ["send_post"]
    p = Poster()
    pilot.send_post(joined, p.http())
    assert post(joined)["state"] == "sending" and p.files == 1
    body, head = p.got[0]
    way = body["platforms"][0]
    assert way["accountId"] == "a1" and way["platformOptions"]["commercialContentType"] == "brand_content" and way["platformOptions"]["privacyLevel"] == "PUBLIC_TO_EVERYONE"
    assert "#ad" in body["content"] and body["publishNow"] and body["mediaItems"][0]["url"] == "https://media.zernio.com/x.mp4"
    assert head["idempotency-key"] == body["externalId"] == post(joined)["request_id"]
    pilot.send_post(joined, p.http())
    assert len(p.got) == 1  # never twice
    p.leg = live()
    pilot.watch_post(joined, p.http())
    assert post(joined)["url"] == TT
    pilot.submit_post(joined, site.http())
    got = post(joined)
    assert got["state"] == "submitted" and got["terms"]["rate"] == 2
    assert site.sent[0]["campaign"] == "cmp_1" and site.sent[0]["url"] == TT
    pilot.submit_post(joined, site.http())
    assert len(site.sent) == 1


def test_refused_upload_comes_back_to_you(joined):
    pilot.send_post(joined, Poster(400).http())
    p = post(joined)
    assert p["state"] == "queued" and "Bad video" in p["auto_error"]
    with db.tx() as c:
        c.execute("DELETE FROM jobs")
    pilot.tick()
    assert not rows("SELECT 1 FROM jobs WHERE kind='send_post'")  # waits for you
    assert desk.release(joined) is None
    pilot.tick()
    assert rows("SELECT 1 FROM jobs WHERE kind='send_post'")


def test_lost_answer_is_never_sent_again(joined):
    ok = Poster()

    def lost(req):
        if req.url.path.endswith("/posts"):
            raise httpx.ReadTimeout("x")
        return ok(req)
    pilot.send_post(joined, httpx.Client(base_url=poster.API, transport=httpx.MockTransport(lost)))
    assert post(joined)["state"] == "sending"
    with pytest.raises(jobs.Later):
        pilot.watch_post(joined, Poster(leg=dict(status="processing")).http())
    with db.tx() as c:
        c.execute("UPDATE posts SET sent_at=now()-interval '2 hours'")
    pilot.watch_post(joined, Poster().http())
    p = post(joined)
    assert p["state"] == "sending" and "can't tell" in p["auto_error"]
    assert desk.posted(joined, TT) is None  # you found it


def test_submission_retries_with_care(joined, site):
    assert desk.posted(joined, TT) is None
    site.refuse = "service_unavailable"
    for _ in range(2):
        with pytest.raises(jobs.Later):
            pilot.submit_post(joined, site.http())
    assert site.sent[0]["idempotency_key"] == site.sent[1]["idempotency_key"]
    site.refuse = "invalid_request"
    with pytest.raises(jobs.Later):
        pilot.submit_post(joined, site.http())
    site.refuse = "conflict"
    pilot.submit_post(joined, site.http())
    assert site.sent[-1]["idempotency_key"] != site.sent[0]["idempotency_key"]
    assert post(joined)["state"] == "posted" and "refused" in post(joined)["auto_error"]


@pytest.mark.parametrize("change,why", [
    ("UPDATE campaigns SET cr_id=NULL", "doesn't list"), ("UPDATE campaigns SET source_key='vyro'", "Only Content Rewards"),
    ("UPDATE settings SET value='0' WHERE key='max_waiting'", "waiting for a decision"), ("UPDATE settings SET value='false' WHERE key='autopilot_on'", "connected"),
    ("DELETE FROM secrets WHERE key='rewards'", "connected"), ("UPDATE settings SET value='{\"user\":{},\"linked\":[\"YouTube\"]}' WHERE key='poster'", "isn't linked")])
def test_never_posts_what_it_cannot_submit(joined, change, why):
    with db.tx() as c:
        c.execute(change)
        assert why in pilot.blocker(c, desk.get(c, joined))
    p = Poster()
    pilot.send_post(joined, p.http())
    assert not p.got and post(joined)["state"] == "queued"


def test_testing_only_is_never_posted(joined):
    with db.tx() as c:
        c.execute("UPDATE campaigns SET no_post=true")
    p = Poster()
    pilot.send_post(joined, p.http())
    pilot.tick()
    assert not p.got and not rows("SELECT 1 FROM jobs WHERE kind='send_post'")


def test_views_decisions_and_payouts_come_in(joined, site):
    desk.posted(joined, TT)
    site.subs = [{"id": "sub_1", "status": "approved", "post": {"url": TT + "?x=1", "views": 9000}}]
    site.pays = [{"id": "pay_1", "status": "paid", "amount": {"value": 1620, "currency": "usd"}, "submission": "sub_1", "campaign": "cmp_1", "paid_at": "2026-12-30T10:00:00Z"},
                 {"id": "pay_2", "status": "pending", "amount": {"value": 500, "currency": "usd"}, "submission": "sub_1"}]
    for _ in range(2):  # a second look adds nothing
        rewards.sync(site.http())
    p = post(joined)
    assert (p["state"], p["views"], p["review"]) == ("submitted", 9000, "approved")
    assert [(float(m["amount"]), m["post_id"]) for m in rows("SELECT * FROM money")] == [(16.2, joined)]
    site.pays[0]["status"] = "reversed"
    rewards.sync(site.http())
    assert one("SELECT sum(CASE WHEN kind='payout' THEN amount ELSE -amount END) s FROM money")["s"] == 0


def test_it_stops_itself_when_the_site_objects(joined, site):
    desk.posted(joined, TT)
    site.subs = [{"id": "s", "status": "pending", "flagged": True, "post": {"url": TT, "views": 1}}]
    rewards.sync(site.http())
    pilot.tick()
    with db.tx() as c:
        assert "flagged" in pilot.brake(c) and not pilot.ready(c)
    assert [r["id"] for r in desk.reminders()].count("brake") == 1 and not [r for r in desk.reminders() if r["id"] == "brake"]
    pilot.switch(True)
    with db.tx() as c:
        assert pilot.ready(c)


@pytest.fixture
def candidate():
    from ravenhall import pipeline
    from test_media import work
    pipeline.save_brief("contentrewards", EXT, "Podcast", "Platforms: TikTok\n$3 per 1K views\n$9,000 of $10,000 left\nFootage: https://e.com/f")
    work("main")
    with db.tx() as c:
        connect(c)
        c.execute("UPDATE campaigns SET state='waiting', verdict='take', score=80, updated_at=now()")
        c.execute("UPDATE briefs SET read_by='code and AI'")


def test_joins_a_good_campaign_once(candidate):
    assert pilot.to_join() == EXT and pilot.to_join() is None
    pilot.join_result(EXT, False, "It asks for something only you can answer")
    with db.tx() as c:
        c.execute("UPDATE campaigns SET join_at=now()-interval '2 days'")
    assert pilot.to_join() is None  # a refusal is final


@pytest.mark.parametrize("change", [
    "UPDATE briefs SET read_by='code only'", "UPDATE campaigns SET score=50", "UPDATE campaigns SET state='needs_answer'", "UPDATE campaigns SET no_post=true",
    """UPDATE campaigns SET facts=facts||'{"red_flags":[{"kind":"regulated"}]}'""", "UPDATE settings SET value='0' WHERE key='joins_per_day'",
    "UPDATE settings SET value='true' WHERE key='paused'", "DELETE FROM secrets WHERE key='ZERNIO_API_KEY'", "UPDATE campaigns SET updated_at=now()-interval '1 day'"])
def test_joins_nothing_doubtful(candidate, change):
    with db.tx() as c:
        c.execute(change)
    assert pilot.to_join() is None


@pytest.mark.parametrize("ai,state,no_post", [("pass", "approved", False), ("you", "yours", False), ("fail", "blocked", False), ("pass", "yours", True)])
def test_approves_only_when_ai_checked_everything(joined, monkeypatch, ai, state, no_post):
    asked = []
    monkeypatch.setattr(check, "measure", lambda p: dict(width=1080, height=1920, seconds=20, audio=True, peak=-3, silent=0, black=0, frozen=False))
    monkeypatch.setattr(check, "with_ai", lambda p, s, judge, *a: asked.extend(judge) or [check.res(j["label"], ai if not no_post else "you", "") for j in judge])
    with db.tx() as c:
        kid = one("SELECT id FROM clips")["id"]
        c.execute("DELETE FROM posts")
        c.execute("UPDATE clips SET state='checking'")
        c.execute("DELETE FROM rules WHERE key='meaning'")
        c.execute("UPDATE briefs SET read_by='code and AI'")
        c.execute("UPDATE campaigns SET no_post=%s", (no_post,))
        f = one("SELECT id FROM footage")["id"]
        c.execute("INSERT INTO moments(footage_id,start_s,end_s,title,score,reasons,body,found_by) VALUES(%s,20,40,'Next',65,'[]','x','t')", (f,))
    clips.check_clip(kid)
    got = one("SELECT state FROM clips WHERE id=%s", kid)["state"]
    if no_post:
        assert got != "approved" and "Worth posting" not in [j["label"] for j in asked]
    else:
        assert got == state and {"Worth posting", "Safe to post"} <= {j["label"] for j in asked}
        assert one("SELECT count(*) n FROM clips")["n"] == (1 if ai == "pass" else 2)  # otherwise the next best moment is tried
        assert [r["platform"] for r in rows("SELECT platform FROM posts")] == (["TikTok"] if ai == "pass" else [])


def test_page_and_keys(me, web_client, monkeypatch):
    page = me.get("/autopilot").text
    assert "Not running yet" in page
    me.post("/autopilot/on", headers=H)
    with db.tx() as c:
        assert not pilot.on(c)  # it can't be started half connected
    me.post("/autopilot/key", data={"name": "ANTHROPIC_API_KEY", "key": "sk-ant-" + "q" * 30}, headers=H)
    page = me.get("/autopilot").text
    assert "q" * 30 not in page and me.get("/health").status_code == 200
    assert "right+key" in me.post("/autopilot/key", data={"name": "ANTHROPIC_API_KEY", "key": "hello"}, headers=H).headers["location"].replace("%20", "+")
    monkeypatch.setattr(google, "http", lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200 if r.headers["x-goog-api-key"][0] == "A" else 403, json={}))))
    assert "refused" in me.post("/autopilot/key", data={"name": "GEMINI_API_KEY", "key": "B" * 39}, headers=H).headers["location"]
    me.post("/autopilot/key", data={"name": "GEMINI_API_KEY", "key": "A" * 39}, headers=H)
    page = me.get("/autopilot").text
    assert "A" * 39 not in page and "0 of 20 clip checks" in page and "approves nothing" in page and "Google's free AI" in me.get("/health").text
    monkeypatch.setattr(poster, "web", lambda: httpx.Client(base_url=poster.API, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": [dict(id="a1", platform="tiktok", status="connected", isActive=True, isEnabled=True, needsReconnection=False), dict(id="a2", platform="instagram", status="disconnected", isActive=False)]}))))
    me.post("/autopilot/key", data={"name": "ZERNIO_API_KEY", "key": "u" * 40}, headers=H)
    assert "Linked: TikTok" in me.get("/autopilot").text
    with db.tx() as c:
        connect(c)
        db.set_setting(c, "autopilot_on", False)
        assert not pilot.ready(c)  # connecting alone never starts it
        assert "sk-ant" not in str(c.execute("SELECT value FROM secrets").fetchall())
    page = me.get("/autopilot").text
    assert "accepting each campaign's terms in your name" in page
    me.post("/autopilot/on", headers=H)
    assert ">Stop</button>" in me.get("/autopilot").text
    me.post("/autopilot/off", headers=H)
    assert ">Start</button>" in me.get("/autopilot").text
    web_client.cookies.clear()
    assert web_client.get("/autopilot").headers["location"] == "/login"
    assert "expired" in web_client.get("/connect/callback?code=a&state=b").text
    assert web_client.get("/link/join").status_code == 403


def test_addon_must_be_new_enough(web_client):
    from ravenhall.core import config
    for v, want in (("", False), ("1.1", False), ("1.2", True), ("1.10", True)):
        web_client.get("/link/todo", headers={"X-Ravenhall-Key": config.LINK_KEY, "X-Ravenhall-Version": v})
        with db.tx() as c:
            assert pilot.addon_ok(c) is want


def test_starting_while_another_part_works():
    """A restart must not need the tables to itself when nothing changed."""
    import threading
    with db.tx() as c:
        c.execute("LOCK TABLE campaigns, posts IN ROW EXCLUSIVE MODE")
        t = threading.Thread(target=db.init, daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive()


def test_every_platform_gets_its_paid_label():
    assert poster.options("Instagram", "Hi")["isPaidPartnership"] and poster.options("YouTube", "Hi #ad\nx") == dict(title="Hi", visibility="public", madeForKids=False, isPaidPartnership=True)


def test_a_failed_video_upload_posts_nothing(joined):
    p = Poster()
    http = httpx.Client(base_url=poster.API, transport=httpx.MockTransport(lambda r: httpx.Response(403) if r.url.host == "store.example" else p(r)))
    pilot.send_post(joined, http)
    assert not p.got and post(joined)["state"] == "queued" and post(joined)["auto_error"]


@pytest.mark.parametrize("key,joins", [("ai3", False), ("hidden_rules", True)])
def test_joins_only_when_the_rules_are_clear(joined, key, joins):
    with db.tx() as c:
        c.execute("UPDATE campaigns SET state='waiting', verdict='take', score=80, updated_at=now()")
        c.execute("UPDATE briefs SET read_by='code and AI'")
        c.execute("DELETE FROM rules")
        c.execute("INSERT INTO rules(brief_id,key,label,value,checked_by,status,question,blocking,before) SELECT max(id),%s,'x','x','ai','unclear','What?',true,'clip' FROM briefs", (key,))
    assert bool(pilot.to_join()) is joins
