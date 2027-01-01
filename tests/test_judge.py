import pytest
from ravenhall.core.db import DEFAULTS
from ravenhall.judge.score import judge, pay_per_clip

GOOD = dict(rates={"any": 2}, platforms=["TikTok", "Instagram", "YouTube"], budget_left=8000, budget_total=10000, clippers=50, open=True)


def test_good_campaign():
    j = judge(GOOD, DEFAULTS, "contentrewards")
    assert j["verdict"] == "take" and j["pay"] == 9.0
    assert sum(r["points"] for r in j["reasons"]) == j["score"]


@pytest.mark.parametrize("change", [
    {"open": False}, {"budget_left": 0}, {"platforms": ["X"]}, {"gambling": True},
    {"red_flags": [{"kind": "fake_engagement", "why": "", "quote": ""}]}, {"min_payout": 50}, {"min_views": 100000}])
def test_skips(change):
    assert judge({**GOOD, **change}, DEFAULTS)["verdict"] == "skip"


def test_unknown_rate_is_never_take():
    assert judge({k: v for k, v in GOOD.items() if k != "rates"}, DEFAULTS)["verdict"] == "maybe"


def test_pay_uses_only_your_platforms_and_the_cap():
    f = dict(rates={"X": 9, "TikTok": 1}, max_payout=3)
    assert pay_per_clip(f, 5000, 0, ["TikTok"]) == 3
    assert pay_per_clip(f, 2000, 0.1, ["TikTok"]) == 1.8
