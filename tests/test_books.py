"""The books: estimated, approved and paid money stay apart, and totals add up."""
import httpx
import pytest
from ravenhall.core import config, db
from ravenhall.money import books
from ravenhall.publishing import desk
from test_dashboard import H, me, web_client  # noqa: F401
from test_desk import TT, approved
from test_media import one, rows

RULES = ("Platforms: TikTok, YouTube\nTikTok: $2 per 1K views\nYouTube: $1 per 1K views\nMinimum payout $4 on TikTok\nMinimum payout $3 on YouTube\n"
         "Maximum payout $50 on TikTok\nMaximum payout $50 on YouTube\nFootage: https://e.com/f")
YT = "https://youtube.com/shorts/abcdefghijk"


def submit(pid, url):
    assert desk.posted(pid, url) is None and desk.submitted(pid) is None


@pytest.fixture
def two():
    """One clip submitted on TikTok and YouTube, on a site with a 10% fee."""
    cid, _ = approved(brief=RULES)
    with db.tx() as c:
        c.execute("UPDATE campaigns SET source_key='contentrewards'")
    ids = {r["platform"]: r["id"] for r in rows("SELECT id,platform FROM posts")}
    submit(ids["TikTok"], TT)
    submit(ids["YouTube"], YT)
    return cid, ids["TikTok"], ids["YouTube"]


def total():
    with db.tx() as c:
        return books.books(c)["total"]


def views(pid, n):
    with db.tx() as c:
        return books.set_views(c, pid, n)


@pytest.mark.parametrize("n,want", [(1000, 0), (1999, 0), (2000, 3.6), (10000, 18), (1_000_000, 45), (None, None)])
def test_estimate_follows_the_terms(n, want):
    assert books.estimate(dict(rate=2, min_payout=4, max_payout=50, min_views=None, fee=0.1), n) == want


def test_three_kinds_of_money_never_mix(two):
    cid, tt, yt = two
    views(tt, 10000), views(yt, 10000)
    t = total()
    assert (t["estimated"], t["awaiting"], t["paid"], t["profit"]) == (27, 0, 0, 0)  # $18 + $9, none of it earned yet
    assert books.review(tt, "approved") is None
    t = total()
    assert (t["estimated"], t["awaiting"], t["profit"]) == (9, 18, 0)
    assert books.record("payout", "$10.00", post_id=tt) is None
    t = total()
    assert (t["estimated"], t["awaiting"], t["paid"], t["profit"]) == (9, 8, 10, 10)
    with db.tx() as c:
        b = books.books(c)
    assert [(g["posts"], g["awaiting"], g["paid"]) for g in b["clips"]] == [(2, 8, 10)]
    assert {g["title"]: g["paid"] for g in b["platforms"]} == {"TikTok": 10, "YouTube": 0}
    assert books.record("cost", "4", campaign_id=cid) is None and books.record("correction", "2.50", campaign_id=cid) is None
    assert total()["paid"] == 7.5 and total()["profit"] == 3.5
    assert "reason" in books.review(yt, "rejected") and books.review(yt, "rejected", "Logo missing") is None
    assert total()["estimated"] == 0 and total()["rejected"] == 1


def test_terms_are_kept_from_the_day_of_submission(two):
    _, tt, _ = two
    views(tt, 10000)
    with db.tx() as c:
        c.execute("""UPDATE campaigns SET facts=facts||'{"rates":{"TikTok":0.1,"YouTube":0.1}}'""")
    assert total()["estimated"] == 18


def test_one_campaign_cannot_hide_what_another_owes(two):
    cid, tt, _ = two
    views(tt, 10000)
    books.review(tt, "approved")
    assert books.record("payout", "100") is None  # not tied to a campaign
    assert total()["awaiting"] == 18 and total()["paid"] == 100


@pytest.mark.parametrize("text,want", [("12,500", 12500), ("12.5k", 12500), ("1.2M", 1200000), ("0", 0), ("many", None), ("-4", None)])
def test_view_counts(text, want):
    assert books.count(text) == want


def test_bad_entries_are_refused(two):
    from datetime import date
    for bad in ("", "0", "-5", "abc", "nan", "1e99"):
        assert books.record("payout", bad)
    assert books.record("gift", "5") and books.record("payout", "5", on=date(1999, 1, 1)) and books.record("payout", "5", post_id=999)
    assert total()["paid"] == 0


def test_money_page(two, me):
    cid, tt, yt = two
    post = lambda path, **d: me.post(path, data=d, headers=H)
    assert "Saved views for 2" in me.get(post("/money/views", **{f"v-{tt}": "10k", f"v-{yt}": "5,000"}).headers["location"]).text
    post(f"/posts/{tt}/review", result="approved")
    post("/money/add", kind="payout", amount="18", post=str(tt))
    page = me.get("/money").text
    assert "$18.00" in page and "$4.50" in page
    post("/money/total", total="20")
    assert "$2.00 is missing" in me.get("/money").text
    post("/money/total", total="18")
    assert "Your records match" in me.get("/money").text
    assert "decision or a payout" in desk.undo(tt)
    assert me.get(f"/posts/{tt}").status_code == me.get("/").status_code == 200
    with db.tx() as c:
        c.execute("UPDATE moments SET title='=HYPERLINK(1)'")
    sheet = me.get("/money.csv").text
    assert "'=HYPERLINK" in sheet and "18.00" in sheet
    mid = one("SELECT id FROM money")["id"]
    post(f"/money/{mid}/remove")
    assert total()["paid"] == 0


def test_stale_views_are_mentioned(two):
    with db.tx() as c:
        assert books.stale(c) == 0
        c.execute("UPDATE posts SET submitted_at=now()-interval '5 days'")
        assert books.stale(c) == 2


def test_youtube_counts_come_from_its_official_service(two, monkeypatch):
    monkeypatch.setattr(config, "YOUTUBE_API_KEY", "secret")
    sent = []

    def answer(req):
        sent.append(req)
        return httpx.Response(200, json={"items": [{"id": "abcdefghijk", "statistics": {"viewCount": "4321"}}]})
    books.youtube_views(httpx.Client(transport=httpx.MockTransport(answer)))
    assert one("SELECT views FROM posts WHERE platform='YouTube'")["views"] == 4321
    assert "secret" not in str(sent[0].url) and not one("SELECT views FROM posts WHERE platform='TikTok'")["views"]
