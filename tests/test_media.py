"""Footage to moments, with real FFmpeg and a real database. Only the speech model is replaced, to keep tests fast."""
import subprocess

import pytest
from ravenhall import pipeline, worker
from ravenhall.core import config, db, jobs
from ravenhall.media import moments, transcribe, vault

LINES = ["So that was the plan back then.", "Why do most people quit the gym in the first month?", "Because they chase a feeling instead of a habit.",
         "I failed for three years before I understood that.", "You need one small promise you never break.", "And then we had lunch."]


def spoken(lines=LINES, each=5.0, pause=1.0):
    t, out = 0.5, []
    for l in lines:
        w = l.split()
        step = (each - pause) / len(w)
        out.append([[x, round(t + i * step, 2), round(t + (i + 1) * step, 2)] for i, x in enumerate(w)])
        t += each
    return out


@pytest.fixture(scope="session")
def clip(tmp_path_factory):
    p = tmp_path_factory.mktemp("v") / "talk.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=10:d=31", "-f", "lavfi", "-i", "sine=d=31", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", str(p)], check=True)
    return p


@pytest.fixture
def place(tmp_path, monkeypatch, clip):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "inbox")
    (tmp_path / "data").mkdir()
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "talk.mp4").write_bytes(clip.read_bytes())
    monkeypatch.setattr(vault, "SPARE", 0)
    calls = []

    def listen(wav, language=None):
        calls.append(wav.stat().st_size)
        for s in spoken():
            yield "en", s[0][1], s[-1][2], s

    monkeypatch.setattr(transcribe, "listen", listen)
    return tmp_path, calls


def work(lane="media"):
    for _ in range(40):
        if not jobs.run_one(worker.HANDLERS, lane):
            return


def one(sql, *a):
    with db.tx() as c:
        return c.execute(sql, a).fetchone()


def rows(sql, *a):
    with db.tx() as c:
        return c.execute(sql, a).fetchall()


@pytest.fixture
def cid():
    n = pipeline.paste_brief("Gym", "Platforms: TikTok\n$2 per 1K views\nClips must be 10 to 20 seconds\nFootage: https://example.com/f")
    work("main")
    assert pipeline.decide(n, "join") is None
    return n


def answer_all(cid):
    for r in rows("SELECT r.id FROM rules r JOIN briefs b ON b.id=r.brief_id WHERE campaign_id=%s AND blocking", cid):
        assert pipeline.answer_rule(r["id"], "none") is None


def test_whole_path(place, cid):
    with db.tx() as c:
        rid = c.execute("UPDATE rules SET key='length', blocking=true WHERE key='meaning' RETURNING id").fetchone()["id"]
    fid, err = vault.add(cid, "Drive link in the brief", inbox_name="talk.mp4")
    assert err is None
    work()
    assert one("SELECT state FROM footage")["state"] == "blocked"  # an open question about length holds the finder up
    assert pipeline.answer_rule(rid, "10 to 20") is None
    work()
    f = one("SELECT * FROM footage")
    assert f["state"] == "ready" and f["language"] == "en" and f["found_by"] == "basic finder"
    ms = rows("SELECT * FROM moments ORDER BY score DESC")
    assert ms and ms[0]["body"].startswith("Why do most people")
    for m in ms:
        assert 9.9 <= m["end_s"] - m["start_s"] <= 20.3
        from ravenhall.media.ff import probe
        seconds, v, a = probe(vault.preview_path(m["id"]))
        assert v and a and abs(seconds - (m["end_s"] - m["start_s"])) < 0.3


def test_decisions_survive_looking_again(place, cid):
    answer_all(cid)
    fid, _ = vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    m = one("SELECT * FROM moments ORDER BY score DESC")
    moments.decide(m["id"], "approved")
    with db.tx() as c:
        transcribe.queue_find(c, fid)
    work()
    assert one("SELECT state FROM moments WHERE id=%s", m["id"])["state"] == "approved"
    assert len(rows("SELECT * FROM moments WHERE body=%s", m["body"])) == 1


def test_stopping_keeps_finished_text(place, cid, monkeypatch):
    answer_all(cid)
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    jobs.run_one(worker.HANDLERS, "media")
    real = jobs.stop_if_paused
    monkeypatch.setattr(jobs, "stop_if_paused", lambda: (_ for _ in ()).throw(jobs.Later("stop", 0)))
    jobs.run_one(worker.HANDLERS, "media")
    f = one("SELECT * FROM footage")
    assert 0 < f["heard_to"] < f["duration"] and len(rows("SELECT * FROM segments")) == 1
    monkeypatch.setattr(jobs, "stop_if_paused", real)
    work()
    assert place[1][1] < place[1][0]  # the second run only listened to the rest
    assert one("SELECT state FROM footage")["state"] == "ready"


def test_long_videos_are_heard_in_parts(place, cid, monkeypatch):
    """A line cut off at the edge of a part is heard whole in the next one, and nothing is lost or doubled."""
    answer_all(cid)
    monkeypatch.setattr(transcribe, "PART", 14)
    starts = []
    real = transcribe.ff.speech_wav

    def cut(src, dst, start, seconds, minutes):
        starts.append((start, seconds))
        real(src, dst, start, seconds, minutes)

    def listen(wav, language=None):
        at, seconds = starts[-1]
        for s in spoken():
            inside = [[w, a - at, min(b - at, seconds)] for w, a, b in s if a >= at - 0.05 and a < at + seconds]
            if inside:
                yield "en", inside[0][1], inside[-1][2], inside

    monkeypatch.setattr(transcribe.ff, "speech_wav", cut)
    monkeypatch.setattr(transcribe, "listen", listen)
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    heard = [w[0] for r in rows("SELECT words FROM segments ORDER BY start_s") for w in r["words"]]
    assert len(starts) > 2 and heard == " ".join(LINES).split()


def test_same_video_is_not_heard_twice(place, cid):
    answer_all(cid)
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    (place[0] / "inbox" / "copy.mp4").write_bytes((place[0] / "inbox" / "talk.mp4").read_bytes())
    vault.add(cid, "Drive link", inbox_name="copy.mp4")
    work()
    assert len(place[1]) == 1 and len(rows("SELECT * FROM footage WHERE state='ready'")) == 2


@pytest.mark.parametrize("make,words", [
    (lambda p: p.write_bytes(b"not a video"), "can't be played"),
    (lambda p: subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", str(p)], check=True), "no sound")])
def test_bad_files_are_explained(place, cid, make, words):
    make(place[0] / "inbox" / "bad.mp4")
    vault.add(cid, "Drive link", inbox_name="bad.mp4")
    work()
    f = one("SELECT * FROM footage")
    assert f["state"] == "failed" and words in f["error"]


def test_changed_file_is_refused(place, cid):
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    (place[0] / "inbox" / "talk.mp4").write_bytes(b"other")
    work()
    assert "changed" in one("SELECT error FROM footage")["error"]


def test_only_listed_files_and_joined_campaigns(place, cid):
    (place[0] / "secret.mp4").write_bytes(b"x")
    assert vault.add(cid, "Drive link", inbox_name="../secret.mp4")[1]
    assert vault.add(cid, "", inbox_name="talk.mp4")[1]
    pipeline.decide(cid, "decline")
    assert vault.add(cid, "Drive link", inbox_name="talk.mp4")[1]


def test_remove_spares_your_folder(place, cid, clip):
    answer_all(cid)
    a, _ = vault.add(cid, "Drive link", inbox_name="talk.mp4")
    with open(clip, "rb") as fh:
        b, err = vault.add(cid, "Drive link", upload=("C:\\x\\..\\up.mp4", fh, 100))
    assert err is None and one("SELECT name FROM footage WHERE id=%s", b)["name"] == "up.mp4"
    work()
    vault.remove(a), vault.remove(b)
    assert (place[0] / "inbox" / "talk.mp4").exists()
    assert not [p for p in (place[0] / "data").rglob("*.mp4")]


def test_lanes_are_separate():
    with db.tx() as c:
        jobs.enqueue(c, "slow", lane="media")
    assert jobs.run_one({"slow": lambda: None}) is False
    assert jobs.run_one({"slow": lambda: None}, "media") is True


def test_sentences_and_limits():
    w = [["Dr.", 0, 1], ["Lee", 1, 2], ["spoke.", 2, 3], ["Then", 3, 4], ["left", 4, 5], ["Next", 8, 9]]
    assert [s["text"] for s in moments.sentences(w)] == ["Dr. Lee spoke.", "Then left", "Next"]
    assert moments.limits({}) == (15, 60) and moments.limits({"length_min": 90}) == (90, 120)
    assert moments.limits({"length_max": 10}) == (10, 10)


def test_ai_picks_are_checked():
    from tests.test_ai import client
    import tests.test_ai as t
    sents = moments.sentences([w for s in spoken() for w in s])
    good = dict(title="Why people quit", why="Strong question", hook=9, complete=8, fit=7)
    t.REPLY_SAVED, t.REPLY = t.REPLY, {"moments": [dict(first_line=1, last_line=3, **good), dict(first_line=4, last_line=99, **good), dict(first_line=0, last_line=5, **good)]}
    sent = []
    try:
        got = moments.with_ai(sents, 10, 20, 5, [dict(label="Topic", value="No politics", answer=None)], client(sent))
    finally:
        t.REPLY = t.REPLY_SAVED
    assert len(got) == 1 and got[0]["score"] == 81 and got[0]["text"].startswith("Why")
    asked = sent[0][0]["messages"][0]["content"]
    assert "No politics" in asked and "\n1 [" in asked


def test_pages(place, cid, clip):
    from fastapi.testclient import TestClient
    from ravenhall.dashboard import app as web
    H = {"origin": "http://testserver"}
    answer_all(cid)
    with TestClient(web.app, follow_redirects=False) as me:
        assert me.get("/moments/1/video").status_code == 303
        me.post("/login", data={"password": "correct-horse-battery"}, headers=H)
        assert "talk.mp4" in me.get(f"/campaigns/{cid}").text
        with open(clip, "rb") as fh:
            r = me.post(f"/campaigns/{cid}/footage", data={"permission": "Drive link", "inbox": ""}, files={"video": ("a.mp4", fh, "video/mp4")}, headers=H)
        page = r.headers["location"]
        assert page.startswith("/footage/") and me.get(page).status_code == 200
        work()
        m = one("SELECT id FROM moments")["id"]
        part = me.get(f"/moments/{m}/video", headers={"range": "bytes=0-9"})
        assert part.status_code == 206 and len(part.content) == 10
        me.post(f"/moments/{m}/approve", headers=H)
        assert "Chosen" in me.get(page).text and "100%" in me.get("/footage").text
        assert me.get("/").status_code == me.get("/health").status_code == 200
        assert me.post(page + "/remove", headers=H).status_code == 303
