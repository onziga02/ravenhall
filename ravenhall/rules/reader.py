"""Combines the code reading and the AI reading into one checklist.

A rule is 'clear' only when it can be traced to words in the brief. Otherwise it becomes a question.
"""
import re

from .extract import extract


def _norm(s):
    return re.sub(r"[\W_]+", " ", s or "").strip().lower()


def quoted(quote, brief):
    """True when the quote really appears in the brief."""
    q = _norm(quote)
    return bool(q) and q in _norm(brief)


def money(v):
    return f"${v:,.2f}".replace(".00", "")


def rule(key, label, value, by="code", quote=None, question=None, blocking=False, before="clip"):
    """`before` says when a question must be answered: before joining, or before making a clip.

    Sites often show the footage and full rules only after joining, so those can't hold up joining."""
    return dict(key=key, label=label, value=value, checked_by=by, quote=quote,
                status="unclear" if question else "clear", question=question, blocking=blocking and bool(question), before=before)


def build(brief, ai=None, submit_minutes=None, has_private=False):
    """Returns (facts, rules). `ai` is an AIReading or None when no AI key is set."""
    found = extract(brief)
    facts = {k: v["value"] for k, v in found.items() if v["sure"]}
    q = lambda k: found[k]["quote"] if k in found else None
    rules = []

    # platforms: the one fact that decides where a clip may legally go
    code_p = found.get("platforms")
    ai_p = sorted(set(ai.platforms)) if ai and quoted(ai.platforms_quote, brief) else None
    if code_p and code_p["sure"] and ai_p and ai_p != code_p["value"]:
        facts.pop("platforms")
        rules.append(rule("platforms", "Platforms", "Two readings disagree", quote=q("platforms"), blocking=True, before="join",
                          question=f"Which platforms are allowed: {', '.join(code_p['value'])} or {', '.join(ai_p)}?"))
    elif code_p and code_p["sure"] or ai_p:
        facts["platforms"] = code_p["value"] if code_p and code_p["sure"] else ai_p
        rules.append(rule("platforms", "Platforms", ", ".join(facts["platforms"]),
                          quote=q("platforms") if code_p and code_p["sure"] else ai.platforms_quote))
    else:
        guess = f" It mentions {', '.join(code_p['value'])}." if code_p else ""
        rules.append(rule("platforms", "Platforms", "Not stated clearly", quote=q("platforms"), blocking=True, before="join",
                          question=f"Which platforms does the campaign allow?{guess}"))

    if "rates" in facts:
        rules.append(rule("rates", "Pay per 1,000 views", ", ".join(
            (f"{p} " if p != "any" else "") + money(v) for p, v in facts["rates"].items()), quote=q("rates")))
    elif "pool" in facts:
        rules.append(rule("pool", "Pay", f"A share of a {money(facts['pool'])} prize pool", quote=q("pool")))
    else:
        rules.append(rule("rates", "Pay per 1,000 views", "Not found", blocking=True, before="join",
                          question="What does it pay per 1,000 views, in US dollars?"))

    if ai and ai.footage and quoted(ai.footage_quote, brief):
        facts["footage"] = ai.footage
        rules.append(rule("footage", "Footage", ai.footage, by="person", quote=ai.footage_quote))
    elif "footage" in facts:
        rules.append(rule("footage", "Footage", facts["footage"], by="person", quote=q("footage")))
    else:
        rules.append(rule("footage", "Footage", "Not stated", by="person", blocking=True,
                          question="Where does the campaign's footage come from? Paste the link or describe it."))

    lo, hi = facts.get("length_min"), facts.get("length_max")
    if lo and hi and lo > hi:
        facts.pop("length_min"), facts.pop("length_max")
        rules.append(rule("length", "Length", "The brief contradicts itself", quote=q("length_min"), blocking=True,
                          question=f"How long may a clip be? I read both {lo} and {hi} seconds."))
    elif lo or hi:
        rules.append(rule("length", "Length", f"{lo} to {hi} seconds" if lo and hi else
                          f"At least {lo} seconds" if lo else f"At most {hi} seconds", quote=q("length_min") or q("length_max")))

    def each(key, one):
        return ", ".join(f"{p} {money(v)}" for p, v in facts[key].items()) if key in facts else money(one)

    for key, label, show in (
            ("min_payout", "Minimum payout", lambda v: each("min_payouts", v)), ("max_payout", "Maximum payout per clip", lambda v: each("max_payouts", v)),
            ("min_views", "Minimum views", lambda v: f"{v:,}"), ("audience", "Audience", str),
            ("paid_countries", "Pays for viewers in", str),
            ("caption_words", "Caption must include", ", ".join), ("banned_words", "Words to avoid", ", ".join),
            ("keep_days", "Keep the post up", lambda v: f"At least {v} days"),
            ("tags", "Tags", lambda v: ", ".join(t + (f" ({' and '.join(facts['tag_platforms'][t])} only)" if t in facts.get("tag_platforms", {}) else "") for t in v))):
        if key in facts:
            rules.append(rule(key, label, show(facts[key]), quote=q(key)))

    if not ai:  # with AI, these are compared with its own rules below
        for key, label in (("dos", "You must"), ("donts", "Never")):
            for i, text in enumerate(facts.get(key, [])):
                rules.append(rule(f"{key}{i}", label, text, by="person", quote=text))

    if "submit_minutes" in facts:
        rules.append(rule("submit_minutes", "Submit the link", f"Within {facts['submit_minutes']} minutes of posting", quote=q("submit_minutes")))
    elif submit_minutes:
        facts["submit_minutes"] = submit_minutes
        rules.append(rule("submit_minutes", "Submit the link", f"Within {submit_minutes} minutes of posting (site rule)"))

    # paid clips are advertising, so the label is always required even when a brief forgets it
    rules.append(rule("disclosure", "Ad label", facts.get("disclosure", "Label the post as an ad (RAVENHALL rule)"), quote=q("disclosure")))

    if "hidden_rules" in facts and not has_private:
        rules.append(rule("hidden_rules", "Hidden rules", "The site shows some rules only after you join", by="person", quote=q("hidden_rules"),
                          blocking=True, question="Join, then paste those rules into the box above. If there were none, write 'none'."))

    if facts.get("chance"):
        facts["red_flags"] = [dict(kind="gambling", why="It may promote paid games of chance, such as prize packs. Check that you are allowed to, and want to.", quote=q("chance"))]

    if ai:
        facts["topic"] = ai.topic
        seen = {_norm(r["quote"]) for r in rules if r["quote"]}
        for i, a in enumerate(ai.rules):
            real = quoted(a.quote, brief)
            if real and _norm(a.quote) in seen and not a.unclear:
                continue
            question = a.question or "What does this rule mean?" if a.unclear else None
            if not real:
                question = f"I could not find the words behind this rule. Is it right? {a.value}"
            rules.append(rule(f"ai{i}", a.label, a.value, by=a.checked_by, quote=a.quote if real else None,
                              question=question, blocking=True))
        said = [_norm(a.quote) for a in ai.rules if quoted(a.quote, brief)]
        for key, label in (("dos", "You must"), ("donts", "Never")):  # a listed rule the AI passed over is still checked
            for i, text in enumerate(facts.get(key, [])):
                if not any(s and (s in _norm(text) or _norm(text) in s) for s in said):
                    rules.append(rule(f"{key}{i}", label, text, by="ai", quote=text))
        facts["red_flags"] = facts.get("red_flags", []) + [dict(kind=x.kind, why=x.why, quote=x.quote) for x in ai.red_flags if quoted(x.quote, brief)]
        if any(x.kind == "gambling" and quoted(x.quote, brief) for x in ai.red_flags):
            facts["gambling"] = True
    else:
        rules.append(rule("meaning", "Everything else", "Check each clip against the full brief, because no AI key is set to read it",
                          by="person", question="Any other rules to check on every clip? You can leave this, or write 'none' if the list above is complete."))
    return facts, rules


def apply_answer(facts, key, answer):
    """Updates the facts from a person's answer. Returns an error message when the answer can't be used."""
    from .extract import MONEY, NUM, number, platforms_in
    if key == "platforms":
        p = platforms_in(answer) + (["X"] if re.search(r"\bx\b", answer, re.I) else [])
        if not p:
            return "Name at least one of TikTok, Instagram, YouTube, Facebook or X."
        facts["platforms"] = sorted(set(p))
    elif key == "rates":
        m = re.search(MONEY, answer) or re.search(NUM, answer)
        if not m or number(m[1], m[2]) <= 0:
            return "Write the amount as a number, such as 1.50."
        facts["rates"] = {"any": number(m[1], m[2])}
    elif key == "length":
        n = [int(x) for x in re.findall(r"\d+", answer)]
        if not n:
            return "Write the length in seconds, such as 20 to 60."
        facts["length_min"], facts["length_max"] = (min(n), max(n)) if len(n) > 1 else (None, n[0])
    elif key == "footage":
        facts["footage"] = answer
    return None
