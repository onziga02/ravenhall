"""The layout below follows live Content Rewards pages read on 1 Jan 2027, with made-up names."""
from ravenhall.pipeline import fingerprint
from ravenhall.rules.extract import extract
from ravenhall.sources import sites

CPM = """Skip to content
Acme pays creators Up to $1.35 per 1,000 views; varies by audience country. Platforms: TikTok, YouTube. $3,560.46 of $7,000.00 budget left. Status: Accepting clips.
Accepting clips
Launched 1 week ago
News
82
CPM
Join Campaign
TikTok
Per 1K views
Up to
$1.35
Min payout
$2.70
Max payout
$400.00
YouTube
Per 1K views
$1.00
Min payout
$2.70
Max payout
$400.00
Pay by viewer country
North AmericaCanada, United States$1.35/1K
Other countriesNot paid
Budget
$3,439 / $7,000
Content requirements1 rule
Visible once you join
Similar live campaigns
Casino Clips
$1/
$9K
5$9/1K"""


def facts(t):
    return {k: v["value"] for k, v in extract(sites.contentrewards(t)).items()}


def test_cpm_page():
    f = facts(CPM)
    assert f["rates"] == {"TikTok": 1.35, "YouTube": 1.0} and f["platforms"] == ["TikTok", "YouTube"]
    assert f["budget_left"] == 3560.46 and f["clippers"] == 82 and f["min_payout"] == 2.7
    assert f["paid_countries"] == "Canada, United States" and f["hidden_rules"] and "gambling" not in f


def test_country_codes_run_together():
    assert facts(CPM.replace("North America", "US, CA"))["paid_countries"] == "Canada, United States"


def test_pool_page():
    f = facts("Acme pays creators $8,000.00 prize pool, split by views. Platforms: TikTok, Instagram. Status: Accepting clips.\n616\n\u2066$8K\u2069 pool\nJoin Campaign")
    assert f["pool"] == 8000 and f["clippers"] == 616 and "rates" not in f


def test_counters_do_not_look_like_new_rules():
    a, b = sites.contentrewards(CPM), sites.contentrewards(CPM.replace("3,560.46", "100.00").replace("3,439", "6,900").replace("\n82\n", "\n90\n").replace("1 week", "2 weeks"))
    assert a != b and fingerprint(a) == fingerprint(b)
    assert fingerprint(a) != fingerprint(a.replace("2.70", "5.00"))
    assert fingerprint("Max 3 clips may be used per day") != fingerprint("Max 5 clips may be used per day")
