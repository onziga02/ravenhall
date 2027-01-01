"""The add-on's route: a joined page comes in, and the rules, footage and moments follow without the person."""
import io
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from ravenhall import pipeline
from ravenhall.core import config, db, jobs
from ravenhall.media import downloads
from ravenhall.sources import link, sites
from test_media import clip, one, place, work  # noqa: F401

ID = "20d56579-a0c2-46dd-96d3-3f68df810602"
DOC = "https://docs.google.com/document/d/1AbcDefGhijKlmn/edit?usp=sharing"
DROP = "https://www.dropbox.com/scl/fi/abc123/Modo-Rips.mp4?rlkey=k1&st=zz9&dl=0"
JOINED = f"""<html><head><title>x</title><script>var a="Sign in"</script></head><body><div><span>secretuser</span></div><h1>Modo Rips Clipping</h1>
<button>Joined</button><button>Submit clip</button><div><div><span>Reference materials</span></div><a aria-label="Open Google Doc" href="{DOC}">Google Doc</a>
<div><span>Source footage</span><span>Required</span></div><a href="{DROP.replace('&', '&amp;')}">Dropbox</a></div>
<div><span>Brief</span></div><p>Caption must say "Modo Rips"</p><p>40%+ T1 (US,UK,CA,AUS)</p><div><span>Content requirements</span></div><p>Use caption</p>
<div>Top clippers</div><p>otherperson</p><p>chat message</p></body></html>"""
BODY = "Clip our show.\nTikTok\nPer 1K views\n$1.50\nPlatforms: TikTok\nClips must be 5-20 seconds\nReference materials: 1, visible once you join"


def web(video, seen=None, cut=None):
    """A stand-in for Dropbox and Google."""
    def answer(req):
        if seen is not None:
            seen.append((str(req.url), req.headers.get("range")))
        h = req.url.host
        if h == "docs.google.com":
            return httpx.Response(200, text="\ufeffKeep posts up for 30 days.\r\nAlways tag @modorips")
        if h == "www.dropbox.com":
            return httpx.Response(302, headers={"location": "https://uc1.dl.dropboxusercontent.com/f"})
        start = int((req.headers.get("range") or "bytes=0-")[6:-1])
        return httpx.Response(206 if start else 200, content=video[start:], headers={"content-type": "application/json", "content-disposition": 'attachment; filename="Modo Rips.mp4"'})
    return lambda: httpx.Client(transport=httpx.MockTransport(answer))


def test_joined_page_keeps_rules_and_drops_people():
    title, state, text = sites.joined(JOINED)
    assert (title, state) == ("Modo Rips Clipping", "joined")
    assert f"Source footage: {DROP}" in text and DOC in text and "40%+ T1" in text
    assert not any(x in text for x in ("secretuser", "otherperson", "chat message"))
    assert sites.joined("<body><a href='/x'>Sign in</a><button>Join Campaign</button></body>")[1] == "signed_out"
    assert sites.joined("<body><p>me</p><button>Join Campaign</button></body>")[1] == "open"


def test_everything_follows_from_joining(place, clip, monkeypatch):
    cid = pipeline.save_brief("contentrewards", ID, "Modo", BODY)
    work("main")
    seen = []
    monkeypatch.setattr(downloads, "client", web(clip.read_bytes(), seen))
    assert ID in link.todo()
    assert link.page(ID, 200, JOINED) is False and ID not in link.todo()
    work("main"), work(), work()
    f = one("SELECT * FROM footage")
    assert one("SELECT state FROM campaigns")["state"] == "joined" and f["name"] == "Modo Rips.mp4" and f["state"] == "ready", f["error"]
    assert one("SELECT count(*) n FROM moments WHERE preview")["n"] > 0
    assert "Dropbox".lower() in f["permission"] and one("SELECT state FROM downloads")["state"] == "done"
    brief = one("SELECT extra FROM briefs ORDER BY version DESC LIMIT 1")["extra"]
    assert "Keep posts up for 30 days." in brief
    facts = one("SELECT facts FROM campaigns")["facts"]
    assert facts["audience"] == "At least 40% US,UK,CA,AUS" and "@modorips" in facts["tags"] and facts["footage"] == DROP
    n = one("SELECT count(*) n FROM briefs")["n"]
    link.page(ID, 200, JOINED.replace("st=zz9", "st=new"))  # Dropbox changes this part
    work("main"), work()
    assert one("SELECT count(*) n FROM footage")["n"] == 1 and one("SELECT count(*) n FROM downloads")["n"] == 1
    link.page(ID, 200, JOINED.replace("st=zz9", "st=new"))
    work("main")
    assert one("SELECT count(*) n FROM briefs")["n"] <= n + 1
    pipeline.add_private_rules(cid, "My own note about this one")
    assert "Keep posts" in one("SELECT extra FROM briefs ORDER BY version DESC LIMIT 1")["extra"]  # both are kept


def test_joined_before_it_was_found():
    link.page(ID, 200, JOINED)
    assert one("SELECT state FROM campaigns")["state"] == "joined"
    assert one("SELECT 1 x FROM jobs WHERE kind='fetch_campaign'")


def test_signed_out_and_refused_stop_the_addon():
    pipeline.save_brief("contentrewards", ID, "Modo", BODY)
    work("main")
    assert link.page(ID, 200, "<a>Sign in</a>") and link.todo() == [ID]
    assert link.page(ID, 403, "") and link.todo() == []


def joined_campaign():
    cid = pipeline.save_brief("contentrewards", ID, "Modo", BODY)
    work("main")
    with db.tx() as c:
        c.execute("UPDATE campaigns SET state='joined' WHERE id=%s", (cid,))
        downloads.queue(c, cid, DROP)
    return cid


def test_download_continues_where_it_stopped(place, clip):
    joined_campaign()
    data, seen = clip.read_bytes(), []
    did = one("UPDATE downloads SET total=%s RETURNING id", len(data))["id"]
    part = config.DATA_DIR / "downloads" / f"{did}.part"
    part.parent.mkdir()
    part.write_bytes(data[:5000])
    downloads.get_footage(did, web(data, seen)())
    f = one("SELECT location FROM footage")
    assert seen[-1][1] == "bytes=5000-" and (config.DATA_DIR / "uploads" / f["location"][7:]).read_bytes() == data and not part.exists()


@pytest.mark.parametrize("reply,words", [
    (httpx.Response(200, html="<html>sign in</html>"), "web page"),
    (httpx.Response(403), "isn't open"),
    (httpx.Response(302, headers={"location": "http://127.0.0.1/secret"}), "doesn't download"),
    (httpx.Response(200, content=b"x", headers={"content-length": str(11 * downloads.GB)}), "limit"),
])
def test_bad_links_are_explained(place, reply, words):
    joined_campaign()
    did = one("SELECT id FROM downloads")["id"]
    with pytest.raises(jobs.GiveUp, match=words):
        downloads.get_footage(did, httpx.Client(transport=httpx.MockTransport(lambda r: reply)))


def test_folders(place, clip):
    joined_campaign()
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a/../../one.mp4", clip.read_bytes())
        f.writestr("notes.txt", "hi")
    reply = httpx.Response(200, content=z.getvalue(), headers={"content-disposition": "attachment; filename*=UTF-8''clips.zip"})
    downloads.get_footage(one("SELECT id FROM downloads")["id"], httpx.Client(transport=httpx.MockTransport(lambda r: reply)))
    assert one("SELECT name FROM footage")["name"] == "one.mp4" and len(list((config.DATA_DIR / "uploads").iterdir())) == 1
    with db.tx() as c:
        downloads.queue(c, one("SELECT id FROM campaigns")["id"], "https://drive.google.com/drive/folders/1AAAAAAAAAAAAA?usp=sharing")
    page = '<a href="https://drive.google.com/file/d/1BBBBBBBBBBBBB/view"><div>ep1.mp4</div></a><a href="https://drive.google.com/file/d/1CCCCCCCCCCCCC/view"><div>notes.pdf</div></a>'
    downloads.get_footage(one("SELECT id FROM downloads ORDER BY id DESC")["id"], httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, html=page))))
    assert one("SELECT url FROM downloads WHERE name='ep1.mp4'")["url"].endswith("1BBBBBBBBBBBBB/view") and not one("SELECT 1 x FROM downloads WHERE name='notes.pdf'")


def test_youtube_is_never_downloaded():
    cid = joined_campaign()
    with db.tx() as c:
        downloads.queue(c, cid, "https://youtu.be/abcdefghijk")
    assert one("SELECT state FROM downloads WHERE url LIKE '%%youtu%%'")["state"] == "skipped"


def test_addon_needs_its_key():
    from ravenhall.dashboard.app import app
    with TestClient(app, base_url="http://localhost:8000") as web_:
        assert web_.get("/link/todo").status_code == 403
        key = {"X-Ravenhall-Key": config.LINK_KEY}
        assert web_.get("/link/todo", headers=key).json() == {"ids": []}
        assert web_.post("/link/page", headers=key, json={"id": ID, "status": 200, "html": "<a>Sign in</a>"}).json() == {"stop": True}
        assert web_.post("/link/page", headers=key, json={"id": "../x", "status": 200, "html": ""}).status_code == 422


def test_not_for_me_wins():
    cid = pipeline.save_brief("contentrewards", ID, "Modo", BODY)
    work("main")
    pipeline.decide(cid, "decline")
    link.page(ID, 200, JOINED)
    assert one("SELECT state FROM campaigns")["state"] == "declined" and not one("SELECT 1 x FROM jobs WHERE kind='read_joined'")


DOCPAGE = """<html><head><style>x</style></head><body><p>Acme</p><table><tr><td><p>MAX PER CLIP</p><p>$300</p></td><td><p>MIN PAYOUT</p><p>$2.00 / IG &amp; TT</p><p>$4.00 / YT</p></td></tr></table>
<table><tr><td><p>Tagging</p></td><td><p>Instagram: @acmepacks</p><p>No other platforms need tagging</p></td></tr></table>
<p>Caption</p><p>Pick one of the samples. In the “Sample Caption” section.</p><p>Must include “Acme Packs”</p><p>Tag the client in your caption only on Instagram.</p><p>Instagram Reels</p><p>@acmepacks</p>
<table><tr><td><p>✅  YOU MUST</p></td><td><p>❌  YOU WILL NOT GET PAID IF</p></td></tr><tr><td><p>Show the product in every clip</p></td><td><p>Saying Acme works with OtherBrand</p></td></tr>
<tr><td><p>Tag the client</p></td><td><p>Promising prizes or free cash</p></td></tr></table><a href="https://www.google.com/url?q=https://drive.google.com/file/d/1BBBBBBBBBBBBB/view&sa=D">Footage</a></body></html>"""


def test_rule_documents_keep_their_tables():
    from ravenhall.rules import reader
    from ravenhall.sources import docs
    from ravenhall.studio import post
    t = docs.text(DOCPAGE)
    assert "https://drive.google.com/file/d/1BBBBBBBBBBBBB/view" in t
    f, rules = reader.build("Platforms: TikTok, Instagram\nCaption must say “Acme Packs”\n" + t)
    assert f["dos"] == ["Show the product in every clip", "Tag the client"]
    assert f["donts"] == ["Saying Acme works with OtherBrand", "Promising prizes or free cash"]
    assert f["caption_words"] == ["Acme Packs"] and f["tag_platforms"] == {"@acmepacks": ["Instagram"]}
    assert f["max_payout"] == 300 and f["min_payout"] == 2
    assert "@acmepacks" not in post.final("Hi", f, "TikTok") and "@acmepacks" in post.final("Hi", f, "Instagram")
    assert [r["value"] for r in rules if r["label"] == "Never"] == f["donts"] and not [r for r in rules if r["key"] == "meaning" and r["blocking"]]


def test_labels_next_to_values_are_split():
    page = JOINED.replace("<p>Use caption</p>", '<div><span>Use caption</span><span>"Gym Daily"</span></div>')
    assert "Source footageRequired" not in sites.joined(page)[2] and 'Use caption"' not in sites.joined(page)[2]
