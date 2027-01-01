"""One small connector for each campaign site. It finds campaign links and turns a page into plain text."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

PATHS = {
    "contentrewards": re.compile(r"^/c/campaigns/([0-9a-f]{8}-[0-9a-f-]{27})/?$"),
}


def links(source_key, list_url, html):
    """[(external_id, url)] in page order, same site only."""
    out, host = {}, urlsplit(list_url).netloc
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        p = urlsplit(urljoin(list_url, a["href"]))
        m = PATHS[source_key].match(p.path)
        if m and p.netloc == host:
            out.setdefault(m[1], f"https://{host}{p.path}")
    return list(out.items())


def text(html):
    """(title, visible text)"""
    s = BeautifulSoup(html, "html.parser")
    og = s.find("meta", property="og:title")
    h1 = s.find("h1")
    title = (h1.get_text(" ", strip=True) if h1 else "") or (og and og.get("content")) or (s.title.get_text(strip=True) if s.title else "")
    for t in s(["script", "style", "noscript", "template", "nav", "header", "footer", "svg"]):
        t.decompose()
    for t in s(["b", "strong", "em", "i", "span", "a", "u", "mark"]):
        t.unwrap()
    s.smooth()
    lines = (re.sub(r"\s+", " ", l).strip() for l in s.get_text("\n").splitlines())
    return title.strip()[:200], "\n".join(l for l in lines if l)


PLATFORM = r"TikTok|Instagram|YouTube|Facebook|X"


def contentrewards(body):
    """Turns the page's loose labels into plain sentences, and cuts off the adverts for other campaigns."""
    body = re.sub(r"[\u2066-\u2069]", "", body)
    body = re.split(r"\nSimilar live campaigns\b", body)[0]
    lines = [l for l in body.splitlines() if l not in ("Skip to content", "Show more", "Join Campaign", "Hidden until you join", "Join to see views")
             and not re.match(r"Rank\d|Join to (?:unlock|see)", l)]
    out, platform, i = [], "", 0
    while i < len(lines):
        l, rest = lines[i], lines[i + 1:i + 4]
        if re.fullmatch(PLATFORM, l) and rest[:1] == ["Per 1K views"]:
            platform = l
        elif l == "Per 1K views" and platform:
            up_to = rest[:1] == ["Up to"]
            out.append(f"{platform}: {'up to ' if up_to else ''}{rest[1 if up_to else 0]} per 1K views")
            i += 2 if up_to else 1
        elif l in ("Min payout", "Max payout") and rest:
            out.append(f"{'Minimum' if l[:3] == 'Min' else 'Maximum'} payout {rest[0]}" + (f" on {platform}" if platform else ""))
            i += 1
        elif l == "Budget" and rest and (m := re.fullmatch(r"(\$[\d.,KkMm]+) ?/ ?(\$[\d.,KkMm]+)", rest[0])):
            out.append(f"{m[1]} of {m[2]} spent")
            i += 1
        elif re.fullmatch(r"[\d,.]+[Kk]?", l) and rest and re.search(r"^CPM$|pool$|^Per post$|^Retainer$", rest[0]):
            out.append(f"{l} clippers")
        elif m := re.match(r"(Reference materials|(?:Content|Creator) requirements)(\d+) ", l + " "):
            out.append(f"{m[1]}: {m[2]}, visible once you join")
        elif l != "Visible once you join":
            if re.search(r"(?:/1K|Not paid)$", l):  # a row of the country table, run together
                l = re.sub(r"(?<=[a-z])(?=\$|Not paid|[A-Z])|(?<=[A-Z]{2})(?=[A-Z][a-z])", ": ", l)
            out.append(l)
        i += 1
    return "\n".join(out)


CLEAN = {"contentrewards": contentrewards}


def readable(body):
    """False for a login wall or an empty shell."""
    return len(body) > 120 and "$" in body


SECTIONS = ("Reference materials", "Source footage", "Brief", "Content requirements", "Creator requirements")


def joined(html):
    """Reads a Content Rewards page fetched while signed in: (title, 'joined' | 'open' | 'signed_out', the rules shown after joining).

    Other people's names and the chat, which come after the rules, are left out."""
    s = BeautifulSoup(html, "html.parser")
    for t in s(["script", "style", "noscript", "template"]):
        t.decompose()
    words = {re.sub(r"\s+", " ", x).strip() for x in s.stripped_strings}
    state = ("joined" if "Joined" in words and any(w.lower().startswith("submit clip") for w in words) and "Join Campaign" not in words
             else "signed_out" if words & {"Sign in", "Log in"} else "open")
    for a in s.find_all("a", href=True):
        p = urlsplit(a["href"])
        if p.scheme in ("http", "https") and not (p.hostname or "").endswith("contentrewards.com"):
            a.replace_with(f"\n{a['href']}\n")
    for t in s.find_all("span"):  # labels and values sit side by side without a space
        if t.next_sibling and not isinstance(t.next_sibling, str) or len(t.get_text(strip=True)) > 12:
            t.insert_after("\n" if t.get_text(strip=True) in SECTIONS or t.get_text(strip=True) == "Use caption" else " ")
    title, body = text(str(s))
    out, section = [], None
    for l in body.splitlines():
        if re.match(r"(Top clippers|Similar live campaigns|Leaderboard|Chat)\b", l):
            if section:
                break
            continue
        head = next((x for x in SECTIONS if re.fullmatch(rf"{x}\s*(Required|Optional)?\s*\d*", l)), None)
        section = head or section
        if section:
            out.append(f"Source footage: {l}" if section == "Source footage" and l.startswith("http") else l)
    return title, state, "\n".join(out)[:30000] if state == "joined" else ""
