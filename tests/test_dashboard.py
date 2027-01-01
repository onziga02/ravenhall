import pytest
from fastapi.testclient import TestClient
from ravenhall import pipeline, worker
from ravenhall.core import jobs
from ravenhall.dashboard import app as web
from tests.test_rules import ICY

H = {"origin": "http://testserver"}


@pytest.fixture
def web_client():
    web.fails.clear()
    with TestClient(web.app, follow_redirects=False) as c:
        yield c


@pytest.fixture
def me(web_client):
    assert web_client.post("/login", data={"password": "correct-horse-battery"}, headers=H).status_code == 303
    return web_client


def test_locked_without_login(web_client):
    for p in ("/", "/campaigns", "/add", "/health"):
        assert web_client.get(p).headers["location"] == "/login"
    assert web_client.post("/pause", headers=H).headers["location"] == "/login"


def test_guessing_is_limited(web_client):
    codes = [web_client.post("/login", data={"password": "x"}, headers=H).status_code for _ in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_other_sites_cannot_act(me):
    assert me.post("/pause", headers={"origin": "https://evil.test"}).status_code == 403
    assert me.post("/pause").status_code == 403


def test_full_visit(me):
    r = me.post("/add", data=dict(title="<script>x</script>", body=ICY, url="https://example.com", source="contentrewards"), headers=H)
    path = r.headers["location"].split("?")[0]
    assert me.get(path).status_code == 200  # before the rules are read
    while jobs.run_one(worker.HANDLERS):
        pass
    html = me.get(path).text
    assert "<script>x" not in html and "Waiting for you" in html and "Minimum payout" in html
    me.post(path + "/join", headers=H)
    assert "rules you see after joining" in me.get(path).text
    for p in ("/", "/campaigns", "/campaigns?state=joined", "/add", "/health"):
        assert me.get(p).status_code == 200
    me.post(path + "/rules", data={"body": "Clips must be 20 to 40 seconds"}, headers=H)
    me.post("/settings", data=dict(platforms=["TikTok"], expected_views=9000, ai_daily_limit_usd=1), headers=H)
    assert "9000" in me.get("/health").text


def test_bad_link_is_refused(me):
    assert "https" in me.post("/add", data=dict(title="a", body="b" * 50, url="javascript:alert(1)"), headers=H).headers["location"]
