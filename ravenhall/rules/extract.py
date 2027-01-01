"""Reads hard facts from a brief with plain code: money, platforms, lengths, deadlines.

Every fact keeps the exact words it came from. Anything doubtful is left out or marked as a guess.
"""
import re

PLATFORMS = {
    "TikTok": r"tik\s?tok",
    "Instagram": r"instagram|\big\b|\breels?\b",
    "YouTube": r"you\s?tube|\byt\b|\bshorts\b",
    "Facebook": r"facebook|\bfb\b",
    "X": r"twitter|(?<![\w/])(?-i:X)(?=\s*(?:\$|,|/|\)|$|and\b|or\b|only\b|posts?\b))",
}
NEGATION = re.compile(r"\b(no|not|don'?t|do not|never|without|except|avoid|excluding|prohibited|banned|forbidden)\b", re.I)
NUM = r"(\d[\d,]*(?:\.\d+)?)\s?([KkMm](?![A-Za-z]))?"
MONEY = r"\$\s?" + NUM
COUNTRY = r"USA?|UK|CA|AUS?|United States|United Kingdom|Canada|Australia|Tier\s?1|English"
UNIT = r"(?:/|per)\s*(1\s?[Kk]\b|1,?000\b|thousand|100\s?[Kk]\b|100,?000\b|1\s?[Mm]\b|1,?000,?000\b|million)"
RATE = re.compile(MONEY + r"(?:\s*(?:-|–|to)\s*" + MONEY + r")?\s*" + UNIT, re.I)
GAMBLING = re.compile(r"\b(casinos?|gambl\w*|betting|sportsbook|wager\w*|slots|roobet|stake\.com|betr|duel\.com)\b", re.I)

CHANCE = re.compile(r"\b(loot ?box\w*|mystery (?:box|pack)\w*|spin(?:s|ning)? (?:to|and|&) win|sweepstakes?|raffles?|(?:card|pack|live) rips?|rip (?:cards|packs)|digital packs?|prize packs?)\b", re.I)


def number(digits, suffix=None):
    return float(digits.replace(",", "")) * {"k": 1e3, "m": 1e6}.get((suffix or "").lower(), 1)


def sentences(text):
    out = []
    for line in text.splitlines():
        out += [s.strip(" \t•*-") for s in re.split(r"(?<=[.!?])\s+", line)]
    return [s for s in out if s]


def platforms_in(s):
    return [p for p, rx in PLATFORMS.items() if re.search(rx, s, re.I)]


def per_thousand(unit):
    u = re.sub(r"[\s,]", "", unit.lower())
    return 1000 if u in ("1m", "1000000", "million") else 100 if u in ("100k", "100000") else 1


def _seconds(n, unit):
    return int(float(n) * (60 if unit.lower().startswith("m") else 1))


def extract(text):
    """Returns {fact: {"value":…, "quote":…, "sure":bool}}."""
    f = {}
    ss = sentences(text)

    late, payouts = [], {}

    def put(key, value, quote, sure=True):
        if key not in f:
            f[key] = {"value": value, "quote": quote[:400], "sure": sure}

    # pay rates
    rates, quote = {}, None
    for i, s in enumerate(ss):
        for m in RATE.finditer(s):
            k = per_thousand(m[5])
            low = number(m[1], m[2]) / k
            # "TikTok: $2 per 1K, YouTube: $1 per 1K": the name belongs to the amount that follows it
            before = re.split(r"[,;]|views", s[:m.start()])[-1]
            after = re.split(r"[,;.$]", s[m.end():])[0]
            names = platforms_in(before) or platforms_in(after)
            # a line holding only a platform name is a label for the amount under it
            if not names and i and re.fullmatch(r"(?:tik\s?tok|instagram(?: reels?)?|you\s?tube(?: shorts?)?|facebook(?: reels?)?|x|twitter)\s*:?", ss[i - 1], re.I):
                names = platforms_in(ss[i - 1])
            for n in names or ["any"]:
                rates.setdefault(n, round(low, 4))
            quote = quote or s
    if len(rates) > 1:
        rates.pop("any", None)  # a headline rate adds nothing once each platform has its own
    if rates:
        put("rates", rates, quote)

    # platforms
    for i, s in enumerate(ss):
        m = re.search(r"\b(?:allowed |eligible |accepted )?platforms?\b\s*:?(.*)", s, re.I)
        if m and not NEGATION.search(s):
            body, j = m[1], i + 1
            found = platforms_in(body)
            if not found and len(s) < 40:  # a heading followed by a list
                while j < len(ss) and len(ss[j]) < 40 and platforms_in(ss[j]):
                    found += platforms_in(ss[j])
                    j += 1
            if found:
                put("platforms", sorted(set(found)), " / ".join(ss[i:j]))
    named = sorted(p for p in rates if p != "any")
    if "platforms" not in f and named:
        put("platforms", named, quote)
    if "platforms" not in f:
        loose = [(p, s) for s in ss if not NEGATION.search(s) for p in platforms_in(s)]
        if loose:
            put("platforms", sorted({p for p, _ in loose}), loose[0][1], sure=False)

    # a label with its amount on the next line
    for i, s in enumerate(ss[:-1]):
        if (m := re.fullmatch(r"(min|max)(?:imum)?(?: payout| pay| per (?:clip|post|video))+\W*", s, re.I)) and (a := re.match(MONEY, ss[i + 1])):
            late.append((f"{m[1].lower()}_payout", number(a[1], a[2]), f"{s} / {ss[i + 1]}"))

    # lists of what to do and what not to do, as written by the document reader
    for key, mark in (("dos", "You must: "), ("donts", "Do not: ")):
        if got := [s[len(mark):] for s in ss if s.startswith(mark)]:
            put(key, got[:40], mark + got[0])

    for s in ss:
        # budget
        if m := re.search(MONEY + r"\s*(?:of|/|out of)\s*" + MONEY + r"\s*(\w+)?", s, re.I):
            a, b = number(m[1], m[2]), number(m[3], m[4])
            if a <= b and b >= 100 and not re.match(r"per|1k", m[5] or "", re.I):
                left = re.search(r"\b(left|remaining|available)\b", s, re.I)
                used = re.search(r"\b(spent|used|paid|claimed)\b", s, re.I)
                put("budget_total", b, s)
                if left and not used:
                    put("budget_left", a, s)
                elif used and not left:
                    put("budget_left", b - a, s)
        if m := re.search(MONEY + r"\s*(?:is |are )?(?:left|remaining|available)\b|(?:left|remaining|available)\s*:?\s*" + MONEY, s, re.I):
            put("budget_left", number(m[1] or m[3], m[2] or m[4]), s)
        if m := re.search(r"\bbudget\b(?:\s+(?:is|of))?\s*:?\s*" + MONEY + r"|" + MONEY + r"\s+(?:total\s+)?budget\b", s, re.I):
            put("budget_total", number(m[1] or m[3], m[2] or m[4]), s)
        # payout limits
        for key, words in (("min_payout", r"min(?:imum)?"), ("max_payout", r"max(?:imum)?")):
            if m := re.search(rf"\b{words}\b[^$.]{{0,25}}?" + MONEY + rf"|" + MONEY + rf"\s*{words}\b", s, re.I):
                put(key, number(m[1] or m[3], m[2] or m[4]), s)
        # a site's own lines give one amount for each platform
        if m := re.fullmatch(r"(Minimum|Maximum) payout " + MONEY + r" on (\w+)", s):
            payouts.setdefault("min_payouts" if m[1] == "Minimum" else "max_payouts", {}).setdefault(m[4], number(m[2], m[3]))
        # minimum views
        if m := (re.search(r"\b(?:min(?:imum)?|at least)\b\s*(?:of\s*)?:?\s*" + NUM + r"\s*views", s, re.I)
                 or re.search(NUM + r"\s*views?\s*min(?:imum)?\b", s, re.I)
                 or re.search(r"\bmin(?:imum)?\s+views?\s*:?\s*" + NUM, s, re.I)):
            put("min_views", int(number(m[1], m[2])), s)
        # length
        u = r"\s*(seconds?|secs?|s|minutes?|mins?)\b"
        if not NEGATION.search(s) and not re.search(r"\bwithin\b", s, re.I):
            if m := re.search(r"(\d+)" + r"(?:\s*(?:seconds?|secs?|s|minutes?|mins?))?\s*(?:-|–|to|and)\s*(\d+)" + u, s, re.I):
                put("length_min", _seconds(m[1], m[3]), s)
                put("length_max", _seconds(m[2], m[3]), s)
            if m := re.search(r"\b(?:at least|min(?:imum)?(?: length)?(?: of)?:?|longer than|over)\s*(\d+)" + u, s, re.I):
                put("length_min", _seconds(m[1], m[2]), s)
            if m := re.search(r"\b(?:under|max(?:imum)?(?: length)?(?: of)?:?|up to|shorter than)\s*(\d+)" + u, s, re.I):
                put("length_max", _seconds(m[1], m[2]), s)
        # submission deadline
        if m := re.search(r"\bwithin\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", s, re.I):
            if re.search(r"submi|post|upload|link", s, re.I):
                put("submit_minutes", int(m[1]) * (60 if m[2].lower().startswith("h") else 1), s)
        # audience
        if m := re.search(r"(\d{1,3})\s*%\+?[^.]{0,40}?\b((?:{C})\b(?:(?:\s*[,/&]\s*|\s+(?:and|or)\s+)(?:and\s+|or\s+)?(?:{C})\b)*)".replace("{C}", COUNTRY), s):
            put("audience", f"At least {m[1]}% {m[2]}", s)
        # advertising label
        if re.search(r"#ad\b|#sponsored|paid partnership|\bdisclos\w+|sponsored label", s, re.I):
            put("disclosure", "Label the post as an ad", s)
        # where the source video is
        if re.search(r"\b(footage|source (?:video|clip|file)s?|raw (?:video|clip|file)s?|content folder)\b", s, re.I) and (m := re.search(r"https?://\S+", s)):
            put("footage", m[0].rstrip(".,)"), s)
        # details the site holds back
        if re.search(r"requirements?:? \d+, visible once you join", s, re.I):
            put("hidden_rules", True, s)
        # prize pools pay a share, not a rate
        if m := re.search(MONEY + r"\s*(?:prize\s+)?pool\b", s, re.I):
            put("pool", number(m[1], m[2]), s)
        # countries that earn
        if m := re.fullmatch(r"(?:[\w ,]+: )?([A-Z][\w ,.&]+?): \$[\d.]+/1K", s):
            put("paid_countries", m[1], s)
        # status
        if re.search(r"not accepting|submissions? closed|campaign (?:has )?(?:ended|closed)|^(?:status:?\s*)?(?:ended|closed|completed)\.?$", s, re.I):
            put("open", False, s)
        elif re.search(r"^(?:status:?\s*)?paused\.?$|campaign (?:is )?(?:currently )?paused|\bstatus:?\s*paused", s, re.I):
            put("open", False, s)
        elif re.search(r"^(?:status:?\s*)?(?:accepting clips|active|open)\.?$|\baccepting clips\b", s, re.I):
            put("open", True, s)
        # clipper count
        if m := re.search(r"\b(\d[\d,.]*)\s?([Kk])?\s+(?:clippers|creators|participants|members)\b", s, re.I):
            put("clippers", int(number(m[1], m[2])), s)
        # how long the post must stay up
        if (m := re.search(r"\b(\d+)\s*days?\b", s, re.I)) and re.search(r"\b(keep|stay|remain|leave|live|up)\b", s, re.I) and re.search(r"\b(posts?|videos?|clips?|up|live)\b", s, re.I):
            put("keep_days", int(m[1]), s)
        # gambling
        if CHANCE.search(s) and not NEGATION.search(s):
            put("chance", True, s)
        if GAMBLING.search(s) and not NEGATION.search(s):
            put("gambling", True, s)

    for key, value, words in late:  # only when nothing clearer was found
        put(key, value, words)
    for key, by in payouts.items():
        if len(set(by.values())) > 1:
            put(key, by, f[key[:-1]]["quote"])

    # words a caption must or must not use
    must, never = [], []
    for i, s in enumerate(ss):
        said = re.findall(r"[\"“]([^\"”“]{2,60})[\"”](?!\s*(?:section|heading|tab|column|part)\b)", s)
        bare = re.sub(r"[\"“][^\"”“]*[\"”]", " ", s)  # a quoted heading such as "Sample Caption" is not about captions
        under = any(re.fullmatch(r"(?:your |the )?captions?\W*", x, re.I) for x in ss[max(0, i - 4):i])
        if said and re.search(r"\b(say|use|mention|include|claim|write|call)\w*\b", s, re.I) and NEGATION.search(s):
            never += [(w.strip(" .,"), s) for w in said]
        elif said and (re.search(r"\bcaptions?\b", bare, re.I) or under and re.search(r"\b(must|include|use|say)\b", bare, re.I)):
            must += [(w.strip(" .,"), s) for w in said]
        elif re.fullmatch(r"use (?:this |the )?caption:?", s, re.I) and i + 1 < len(ss) and len(ss[i + 1]) <= 80:
            must.append((ss[i + 1], s + " / " + ss[i + 1]))
    for key, got in (("caption_words", must), ("banned_words", never)):
        if got:
            put(key, list({w.lower(): w for w, _ in reversed(got)}.values())[::-1], got[0][1])

    tags, where, everywhere = [], {}, None
    for i, s in enumerate(ss):
        if not NEGATION.search(s):
            here = re.findall(r"(?<!\w)[#@][A-Za-z]\w{1,40}", s)
            tags += [(t, s) for t in here]
            named = platforms_in(re.sub(r"[#@]\w+", "", s))
            label = re.match(r"[\w /&,]{2,40}:\s*[#@]", s)  # "Instagram: @brand"
            if here and re.fullmatch(r"\W*(?:[#@]\w+[\s,]*)+", s) and i and len(ss[i - 1]) < 30 and not re.search(r"[#@]", ss[i - 1]):
                named = platforms_in(ss[i - 1])  # a platform's name on the line above
                label = label or named
            if named and here and (label or re.search(r"\bonly\b|\bon\b", s, re.I)):
                where.update({t: sorted({*where.get(t, []), *named}) for t in here})
            elif named and re.search(r"\btag", s, re.I) and re.search(r"\bonly\b", s, re.I):
                everywhere = named  # "Tag the client only on Instagram"
    if everywhere:
        where = {**{t: everywhere for t, _ in tags}, **where}
    if where:
        put("tag_platforms", where, tags[0][1])
    if tags:
        put("tags", sorted({t for t, _ in tags}, key=str.lower), tags[0][1])
    return f
