"""Scores a campaign from 0 to 100 and explains every point in plain words."""

FEES = {"contentrewards": 0.10}
BAD_FLAGS = {
    "fake_engagement": "It asks for fake views or engagement", "hidden_ad": "It asks you to hide that the post is an ad",
    "misleading": "It asks for misleading claims", "impersonation": "It involves impersonation",
    "pay_to_join": "It asks you to pay to join", "adult": "It involves adult content",
}


def pay_per_clip(facts, views, fee, platforms):
    """What one clip pays on its best usable platform at `views`, after the site's fee."""
    rates = facts.get("rates") or {}
    usable = [v for p, v in rates.items() if p == "any" or p in platforms]
    if not usable or views < (facts.get("min_views") or 0):
        return 0.0
    pay = max(usable) * views / 1000
    if pay < (facts.get("min_payout") or 0):
        return 0.0
    return round(min(pay, facts.get("max_payout") or pay) * (1 - fee), 2)


def judge(facts, settings, source_key="", open_questions=0):
    """Returns dict(score, verdict, reasons, pay). verdict: take, maybe or skip."""
    mine, views = settings["platforms"], settings["expected_views"]
    usable = [p for p in facts.get("platforms") or [] if p in mine]
    fee = FEES.get(source_key, 0)
    pay = pay_per_clip(facts, views, fee, usable)

    stop = []
    if facts.get("open") is False:
        stop.append("The campaign is not accepting clips")
    if facts.get("budget_left") == 0:
        stop.append("The budget is used up")
    if facts.get("platforms") and not usable:
        stop.append(f"It only allows {', '.join(facts['platforms'])}, which you don't use")
    if facts.get("gambling") and not settings["allow_gambling"]:
        stop.append("It promotes gambling, which is switched off")
    stop += [BAD_FLAGS[f["kind"]] for f in facts.get("red_flags", []) if f["kind"] in BAD_FLAGS]
    if stop:
        return dict(score=0, verdict="skip", reasons=[dict(points=None, text=t) for t in dict.fromkeys(stop)], pay=pay)

    why = []

    def add(got, out_of, text):
        why.append(dict(points=round(got), out_of=out_of, text=text))

    # pay, 35 points: $10 a clip at the expected views earns them all
    if facts.get("rates"):
        if pay:
            add(min(pay / 10, 1) * 35, 35, f"About ${pay:,.2f} per clip at {views:,} views" + (f", after the {fee:.0%} fee" if fee else ""))
        else:
            add(0, 35, f"A clip with {views:,} views would earn nothing, because it is under the campaign's minimum")
    elif facts.get("pool"):
        share = facts["pool"] / max(facts.get("clippers") or 1, 1) * (1 - fee)
        known = bool(facts.get("clippers"))
        add(min(share / 100, 1) * 35 if known else 8, 35, f"A ${facts['pool']:,.0f} prize pool" + (f", about ${share:,.0f} for each of its {facts['clippers']:,} clippers" if known else ""))
    else:
        add(0, 35, "The pay rate is unknown")

    # money left, 25 points
    left, total = facts.get("budget_left"), facts.get("budget_total")
    if left is not None:
        share = f" ({left / total:.0%} of the budget)" if total else ""
        add(min(left / 5000, 1) * 25, 25, f"${left:,.0f} left{share}")
    elif facts.get("pool"):
        add(12, 25, "The pool is shared out when the campaign ends")
    else:
        add(8, 25, "The money left is unknown")

    # competition, 15 points: budget left for each clipper already there
    n = facts.get("clippers")
    if n and left is not None:
        each = left / n
        add(min(each / 50, 1) * 15, 15, f"{n:,} clippers share it, about ${each:,.0f} each")
    else:
        add(5, 15, "The number of competing clippers is unknown")

    # reach, 15 points
    add(min(len(usable) / 3, 1) * 15, 15, f"You can post on {len(usable)} of its platforms: {', '.join(usable)}" if usable else "The allowed platforms are unknown")

    # clarity, 10 points
    add(max(10 - 3 * open_questions, 0), 10, "The rules are clear" if not open_questions else f"{open_questions} rule{'s' * (open_questions > 1)} still need an answer")

    score = sum(w["points"] for w in why)
    if facts.get("audience"):
        score -= 10
        why.append(dict(points=-10, text=f"It wants a specific audience: {facts['audience']}"))
    if facts.get("paid_countries"):
        score -= 15
        why.append(dict(points=-15, text=f"It pays only for viewers in {facts['paid_countries']}"))
    score = max(score, 0)
    # a clip that would pay nothing is never worth taking, however good the rest looks
    verdict = ("skip" if score < 35 else "maybe") if facts.get("pool") and not facts.get("rates") else "maybe" if not facts.get("rates") else "skip" if not pay or score < 35 else "take" if score >= 60 else "maybe"
    return dict(score=score, verdict=verdict, reasons=why, pay=pay)
