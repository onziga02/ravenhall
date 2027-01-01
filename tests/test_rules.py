"""Briefs are written to match the facts seen on real campaign pages in Dec 2026, in several layouts."""
import pytest
from ravenhall.rules.ai import AIReading
from ravenhall.rules.extract import extract
from ravenhall.rules.reader import build, quoted

ICY = """DirectorICY Clipping Campaign
Accepting clips
3 creators
$20 of $1,000 used
TikTok $1.50 per 1K views
Instagram $1.50 per 1K views
YouTube $1.00 per 1K views
X $1.00 per 1K views
Minimum payout $5.00
Maximum payout $200.00"""


def v(text):
    return {k: x["value"] for k, x in extract(text).items()}


def test_real_shape():
    f = v(ICY)
    assert f["rates"] == {"TikTok": 1.5, "Instagram": 1.5, "YouTube": 1.0, "X": 1.0}
    assert f["platforms"] == ["Instagram", "TikTok", "X", "YouTube"]
    assert (f["budget_total"], f["budget_left"], f["min_payout"], f["max_payout"]) == (1000, 980, 5, 200)
    assert f["open"] is True and f["clippers"] == 3


@pytest.mark.parametrize("text,key,want", [
    ("Earn $750 per 1M views", "rates", {"any": 0.75}),
    ("Pays $2/1K views on TikTok, $1/1K views on YouTube", "rates", {"TikTok": 2, "YouTube": 1}),
    ("TikTok: $2 per 1K, YouTube: $1 per 1K", "rates", {"TikTok": 2, "YouTube": 1}),
    ("$1.25–$2 per 1K views", "rates", {"any": 1.25}),
    ("$14.6K/$23.6K spent", "budget_left", 9000),
    ("$2,016 of $5,000 remaining", "budget_left", 2016),
    ("Clips must be 20-60 seconds", "length_max", 60),
    ("Clips must be between 1 and 3 minutes", "length_min", 60),
    ("Keep it under 45s", "length_max", 45),
    ("Submit your link within 1 hour of posting", "submit_minutes", 60),
    ("Minimum 5,000 views to get paid", "min_views", 5000),
    ("Audience must be at least 50% US", "audience", "At least 50% US"),
    ("Use #ad and tag @brand", "tags", ["#ad", "@brand"]),
    ("Platforms: TikTok, Instagram Reels", "platforms", ["Instagram", "TikTok"]),
    ("Platforms\nTikTok\nYouTube Shorts\nRules", "platforms", ["TikTok", "YouTube"]),
    ("Status: Paused", "open", False),
    ("Footage: https://example.com/folder", "footage", "https://example.com/folder"),
])
def test_facts(text, key, want):
    assert v(text)[key] == want


@pytest.mark.parametrize("text,key", [
    ("Do not post on Facebook", "platforms"),
    ("No gambling or casino content", "gambling"),
    ("Do not pause between words for 10 seconds or 20 seconds", "length_max"),
    ("The speaker paused and the crowd went quiet", "open"),
    ("Clips are 1080x1920 and mix x and y", "platforms"),
])
def test_not_facts(text, key):
    assert key not in extract(text)


def by(rules):
    return {r["key"]: r for r in rules}


def test_loose_platform_mention_is_a_question_not_a_fact():
    facts, rules = build("We love TikTok creators. $1 per 1K views")
    assert "platforms" not in facts
    assert by(rules)["platforms"]["blocking"] and by(rules)["platforms"]["before"] == "join"


def test_without_ai_the_person_confirms_the_rest():
    _, rules = build(ICY)
    r = by(rules)
    assert r["meaning"]["question"] and not r["meaning"]["blocking"] and r["footage"]["blocking"]  # it goes to each clip instead
    assert r["meaning"]["before"] == r["footage"]["before"] == "clip"


def test_every_code_rule_shows_real_words():
    for r in build(ICY)[1]:
        assert r["quote"] is None or quoted(r["quote"].replace(" / ", " "), ICY)


def reading(**k):
    return AIReading(**{**dict(platforms=[], platforms_quote=None, footage=None, footage_quote=None, topic="t", rules=[], red_flags=[]), **k})


def test_invented_ai_rule_becomes_a_question():
    fake = dict(label="Logo", value="Show the logo", quote="logo must be visible", checked_by="ai", unclear=False, question=None)
    r = by(build(ICY, reading(rules=[fake]))[1])["ai0"]
    assert r["status"] == "unclear" and r["blocking"] and r["quote"] is None


def test_disagreement_on_platforms_asks():
    text = "Platforms: TikTok, YouTube\n$1 per 1K views"
    facts, rules = build(text, reading(platforms=["TikTok"], platforms_quote="Platforms: TikTok, YouTube"))
    assert "platforms" not in facts and by(rules)["platforms"]["blocking"]


def test_ad_label_always_present():
    assert by(build("hello")[1])["disclosure"]


def test_contradicting_length_asks():
    assert by(build("At least 90 seconds. Max 60 seconds.")[1])["length"]["blocking"]
