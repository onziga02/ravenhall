"""Moments in a video without speech."""
import subprocess

from ravenhall.media import action, moments, transcribe, vault
from ravenhall.studio import check
from test_media import cid, clip, one, place, rows, work  # noqa: F401


def film(p):
    """60 seconds: still and quiet, with loud, moving parts at 20 to 24 and 45 to 49."""
    busy = "between(t,20,24)+between(t,45,49)"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=gray:s=320x180:r=10:d=60", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=60",
                    "-f", "lavfi", "-i", "anoisesrc=d=60:a=0.5:seed=1", "-filter_complex", f"[0][1]overlay=enable='{busy}'[v];[2]volume='if({busy},1,0.1)':eval=frame[a]",
                    "-map", "[v]", "-map", "[a]", "-g", "10", "-c:v", "libx264", "-preset", "ultrafast", str(p)], check=True)


def test_action_is_found_without_speech(place, cid, monkeypatch):
    film(place[0] / "inbox" / "talk.mp4")
    monkeypatch.setattr(transcribe, "listen", lambda wav, language=None: iter(()))
    vault.add(cid, "Drive link", inbox_name="talk.mp4")
    work()
    f = one("SELECT * FROM footage")
    assert f["state"] == "ready" and "action finder" in f["found_by"], f["error"]
    got = sorted((m["start_s"], m["end_s"]) for m in rows("SELECT * FROM moments"))
    assert len(got) == 2
    for (a, b), (x, y) in zip(got, [(20, 24), (45, 49)]):
        assert a < x and a < y <= b + 2 and 9.9 <= b - a <= 20.3
    assert one("SELECT count(*) n FROM clips")["n"] == 2


def test_talking_videos_use_speech_only():
    talk = [dict(start=0, end=50, text="x")]
    assert not action.sparse(talk, 60) and action.sparse(talk, 600)


def test_chance_and_swearing_are_flagged():
    from ravenhall.rules import reader
    f, _ = reader.build("Show a card rip and the reaction in every clip. $1.50 per 1K views")
    assert f["red_flags"] and not f.get("gambling")
    assert check.language("well shit happens")[0]["status"] == "you" and not check.language("a classic pass")
