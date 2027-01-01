"""The engine, Scout and pipeline working together on a real database, against a pretend website."""
import httpx
import pytest
from ravenhall import pipeline, worker
from ravenhall.core import db, jobs
from ravenhall.sources import scout
from ravenhall.sources.fetch import Fetcher
from tests.test_rules import ICY

ID = "e584aad2-21c0-4521-9e55-de4397d51d7c"
LIST = f'<a href="/c/campaigns/{ID}">one</a><a href="/c/campaigns/{ID}">again</a><a href="https://evil.test/c/campaigns/{ID}">x</a>'


def page(body):
    return "<html><nav>Sign in</nav><h1>DirectorICY</h1><div>" + "</div><div>".join(body.splitlines()) + "</div></html>"


@pytest.fixture
def site(monkeypatch):
    s = dict(robots=(200, "User-agent: *\nDisallow: /api/"), list=(200, LIST), campaign=(200, page(ICY)), hits=[])

    def reply(req):
        s["hits"].append(req.url.path)
        code, text = s["robots"] if req.url.path == "/robots.txt" else s["campaign"] if ID in req.url.path else s["list"]
        return httpx.Response(code, text=text, headers={"location": "https://elsewhere.test/login"} if code == 302 else {})

    monkeypatch.setattr(scout, "fetcher", Fetcher(httpx.MockTransport(reply), delay=0))
    return s


def q(sql, *a):
    with db.tx() as c:
        return c.execute(sql, a).fetchall()


def scan():
    with db.tx() as c:
        jobs.enqueue(c, "scan_source", {"key": "contentrewards"})
    while jobs.run_one(worker.HANDLERS):
        pass


def only():
    rows = q("SELECT * FROM campaigns")
    assert len(rows) == 1
    return rows[0]


def test_scan_to_waiting(site):
    scan()
    c = only()
    assert c["title"] == "DirectorICY" and c["state"] == "waiting" and c["score"]
    assert q("SELECT health FROM sources WHERE key='contentrewards'")[0]["health"] == "working"


def test_rescan_updates_money_without_reading_again(site):
    scan()
    site["campaign"] = (200, page(ICY.replace("$20 of", "$900 of")))
    scan()
    assert only()["facts"]["budget_left"] == 100
    assert len(q("SELECT * FROM briefs")) == 1


def test_changed_rule_makes_a_new_version(site):
    scan()
    site["campaign"] = (200, page(ICY.replace("$5.00", "$9.00")))
    scan()
    assert only()["facts"]["min_payout"] == 9 and len(q("SELECT * FROM briefs")) == 2


def test_joined_campaign_pauses_and_returns(site):
    scan()
    assert pipeline.decide(only()["id"], "join") is None
    site["campaign"] = (200, page(ICY.replace("Accepting clips", "Paused")))
    scan()
    assert only()["state"] == "paused"
    site["campaign"] = (200, page(ICY))
    scan()
    assert only()["state"] == "joined"


def test_private_rules_survive_a_public_change(site):
    scan()
    cid = only()["id"]
    pipeline.decide(cid, "join")
    pipeline.add_private_rules(cid, "Clips must be 20 to 40 seconds.")
    site["campaign"] = (200, page(ICY.replace("$5.00", "$9.00")))
    scan()
    f = only()["facts"]
    assert f["length_max"] == 40 and f["min_payout"] == 9


def test_refusal_stops_the_source(site):
    site["list"] = (403, "no")
    scan()
    s = q("SELECT * FROM sources WHERE key='contentrewards'")[0]
    assert s["health"] == "blocked" and not s["enabled"]


def test_robots_refusal_is_obeyed(site):
    site["robots"] = (200, "User-agent: *\nDisallow: /c/")
    scan()
    assert site["hits"] == ["/robots.txt"]


def test_login_redirect_is_not_followed(site):
    site["list"] = (302, "")
    scan()
    assert q("SELECT health FROM sources WHERE key='contentrewards'")[0]["health"] == "blocked"


def test_slow_down_waits_without_using_attempts(site):
    site["list"] = (429, "")
    scan()
    j = q("SELECT * FROM jobs")[0]
    assert j["state"] == "queued" and j["attempts"] == 0


def test_login_wall_is_reported(site):
    site["campaign"] = (200, "<h1>x</h1><p>Sign in</p>")
    scan()
    assert not q("SELECT * FROM campaigns")
    assert "after login" in q("SELECT error FROM jobs WHERE state='failed'")[0]["error"]


def test_answers_flow():
    cid = pipeline.paste_brief("P", "We love TikTok clips. Nothing else is written here at all.")
    while jobs.run_one(worker.HANDLERS):
        pass
    assert only()["state"] == "needs_answer" and pipeline.decide(cid, "join")
    with db.tx() as c:
        rules = {r["key"]: r for r in pipeline.current_rules(c, cid)}
    assert pipeline.answer_rule(rules["platforms"]["id"], "MySpace")
    assert pipeline.answer_rule(rules["platforms"]["id"], "TikTok and Instagram") is None
    assert pipeline.answer_rule(rules["rates"]["id"], "$3") is None
    c = only()
    assert c["state"] == "waiting" and c["facts"]["rates"] == {"any": 3}
    assert pipeline.decide(cid, "join") is None


def test_failed_job_retries_then_stops():
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("x")

    with db.tx() as c:
        jobs.enqueue(c, "boom", dedupe="b")
        jobs.enqueue(c, "boom", dedupe="b")
    assert len(q("SELECT * FROM jobs")) == 1
    for _ in range(6):
        jobs.run_one({"boom": boom})
        q("UPDATE jobs SET run_at=now() RETURNING 1")
    assert len(calls) == 4 and q("SELECT state FROM jobs")[0]["state"] == "failed"


def test_crashed_job_is_picked_up_again():
    done = []
    with db.tx() as c:
        jobs.enqueue(c, "j")
        c.execute("UPDATE jobs SET state='running', attempts=1, locked_at=now()-interval '1 hour'")
    jobs.run_one({"j": lambda: done.append(1)})
    assert done == [1]


def test_stop_switch():
    with db.tx() as c:
        jobs.enqueue(c, "j")
        db.set_setting(c, "paused", True)
    assert jobs.run_one({"j": lambda: None}) is False
