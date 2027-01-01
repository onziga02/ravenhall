"""The publish desk: pacing, links, deadlines and holds."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from ravenhall import pipeline
from ravenhall.core import config, db
from ravenhall.publishing import desk
from ravenhall.studio import clips
from test_dashboard import H, me, web_client  # noqa: F401
from test_media import one, rows

TT = "https://www.tiktok.com/@me/video/7301234567890"
CFG = dict(post_gap_hours=3, posts_per_day=3, post_from=10, post_to=22)
DXB = ZoneInfo("Asia/Dubai")


def approved(n=1, brief="Platforms: TikTok, Instagram\n$2 per 1K views\nSubmit within 30 minutes of posting\nKeep posts up for 30 days\nFootage: https://e.com/f"):
    """A joined campaign with n approved clips, without rendering anything."""
    from test_media import work
    cid = pipeline.paste_brief("Gym", brief)
    work("main")
    pipeline.decide(cid, "join")
    ids = []
    with db.tx() as c:
        for k in ("post_from", "post_to", "post_gap_hours"):  # always inside posting hours, whatever the clock says
            db.set_setting(c, k, {"post_from": 0, "post_to": 24, "post_gap_hours": 3}[k])
        f = c.execute("INSERT INTO footage(campaign_id,name,location,size,permission,duration,state) VALUES(%s,'a.mp4','inbox:a.mp4',1,'x',60,'ready') RETURNING id", (cid,)).fetchone()["id"]
        for i in range(n):
            m = c.execute("INSERT INTO moments(footage_id,start_s,end_s,title,score,reasons,body,found_by) VALUES(%s,0,20,%s,70,'[]','x','t') RETURNING id", (f, f"Clip {i}")).fetchone()["id"]
            ids.append(c.execute("INSERT INTO clips(moment_id,state,caption) VALUES(%s,'passed','A caption') RETURNING id", (m,)).fetchone()["id"])
    for k in ids:
        assert clips.decide(k, "approve") is None
    return cid, ids


def post(platform="TikTok"):
    with db.tx() as c:
        return desk.get(c, one("SELECT id FROM posts WHERE platform=%s ORDER BY id LIMIT 1", platform)["id"])


def test_pacing_respects_hours_gap_and_daily_limit():
    at = datetime(2027, 1, 1, 21, 30, tzinfo=DXB).astimezone(timezone.utc)
    got = [t.astimezone(DXB) for t in desk.plan(5, [], at, CFG, DXB)]
    assert [(t.day, t.hour) for t in got] == [(1, 21), (2, 10), (2, 13), (2, 16), (3, 10)]
    late = desk.plan(1, [at], at + timedelta(minutes=5), CFG, DXB)[0].astimezone(DXB)
    assert (late.day, late.hour) == (2, 10)
    assert desk.plan(1, [], at, {**CFG, "post_to": 24}, DXB)[0] == at


@pytest.mark.parametrize("platform,url,want", [
    ("TikTok", TT + "?is_from=x", TT), ("TikTok", "vm.tiktok.com/ZMabc/", "https://vm.tiktok.com/ZMabc"), ("TikTok", "https://www.tiktok.com/@me", None),
    ("TikTok", "https://tiktok.com.evil.test/@me/video/1", None), ("Instagram", "https://www.instagram.com/reel/Cabc_1/?igsh=1", "https://www.instagram.com/reel/Cabc_1"),
    ("YouTube", "https://youtube.com/shorts/abcdefghijk?si=1", "https://youtube.com/shorts/abcdefghijk"), ("YouTube", "https://www.youtube.com/watch?v=abcdefghijk&t=1", "https://www.youtube.com/watch?v=abcdefghijk"),
    ("Facebook", "https://www.facebook.com/reel/123456", "https://www.facebook.com/reel/123456"), ("X", "https://x.com/me/status/12", "https://x.com/me/status/12"),
    ("X", "javascript:alert(1)", None)])
def test_links(platform, url, want):
    assert desk.clean_link(platform, url) == want


def test_whole_posting_path(me):
    approved(2)
    assert one("SELECT count(*) n FROM posts")["n"] == 4
    p = post()
    assert p["ready"] and "#ad" in p["text"]
    page = me.get(f"/posts/{p['id']}").text
    assert "30 minutes after posting" in page and "Branded content" in page
    assert "Ready to post" in me.get("/").text and "Planned" in me.get("/queue").text
    go = lambda a, **d: me.post(f"/posts/{p['id']}/{a}", data=d, headers=H).headers["location"]
    assert "link" in go("posted", url="https://example.com")  # not a TikTok link, so nothing happens
    assert post()["state"] == "queued"
    go("posted", minutes_ago=10)
    p = post()
    assert p["state"] == "posted" and 19 < (p["deadline"] - desk.now()).total_seconds() / 60 < 20.1
    second = one("SELECT due_at FROM posts WHERE platform='TikTok' AND state='queued'")["due_at"]
    assert second >= p["posted_at"] + timedelta(hours=3) - timedelta(seconds=1)
    assert "Paste" in go("submitted").replace("%20", " ")
    go("link", url=TT)
    assert go("submitted") .startswith("/queue") and post()["state"] == "submitted"
    assert "Keep it up until" in me.get("/queue").text
    with db.tx() as c:  # one link can't serve two posts
        other = c.execute("SELECT id FROM posts WHERE platform='TikTok' AND state='queued'").fetchone()["id"]
    assert "already used" in desk.posted(other, TT)
    assert "already posted" in clips.decide(p["clip_id"], "reject")


def test_reminders_come_once_and_get_urgent():
    approved()
    assert len(desk.reminders()) == 2 and desk.reminders() == []
    pid = post()["id"]
    desk.posted(pid, minutes_ago=1)
    assert desk.reminders() == []
    titles = []
    for ago in (12, 25, 40):
        with db.tx() as c:
            c.execute("UPDATE posts SET posted_at=now()-make_interval(mins=>%s) WHERE id=%s", (ago, pid))
        titles += [r["title"] for r in desk.reminders()]
    assert [t[:2] for t in titles] == ["18", "5 ", "Th"] and post()["late"]
    assert desk.submitted(pid, TT) is None and desk.reminders() == []


def test_closed_changed_or_test_campaigns_are_held():
    cid, (k,) = approved()
    pipeline.decide(cid, "test")
    assert post()["held"].startswith("Testing only") and not post()["ready"] and desk.reminders() == []
    pipeline.decide(cid, "real")
    assert post()["ready"]
    with db.tx() as c:
        c.execute("UPDATE campaigns SET facts=facts||'{\"open\":false}' WHERE id=%s", (cid,))
        pipeline.rejudge(c, cid)
    assert "isn't accepting" in post()["held"] and post()["due_at"] is None
    with db.tx() as c:
        c.execute("UPDATE campaigns SET facts=facts||'{\"open\":true}' WHERE id=%s", (cid,))
        pipeline.rejudge(c, cid)
        c.execute("UPDATE clips SET state='blocked'")
    assert "approval again" in post()["held"]


def test_undo_skip_and_time_zone(me):
    approved()
    pid = post()["id"]
    desk.posted(pid, TT)
    assert desk.undo(pid) is None and post()["state"] == "queued" and not post()["url"]
    assert desk.skip(pid) is None and desk.posted(pid)
    assert me.post("/timezone", data={"zone": "Asia/Dubai"}, headers=H).status_code == 200
    assert me.post("/timezone", data={"zone": "../etc"}, headers=H).status_code == 400
    assert 'data-zone="Asia/Dubai"' in me.get("/queue").text


def test_addon_gets_reminders_with_its_key(web_client):
    approved()
    assert web_client.get("/link/reminders").status_code == 403
    got = web_client.get("/link/reminders", headers={"X-Ravenhall-Key": config.LINK_KEY}).json()
    assert got[0]["path"].startswith("/posts/")
