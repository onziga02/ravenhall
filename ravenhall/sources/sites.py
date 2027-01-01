"""One small connector for each campaign site. It finds campaign links and turns a page into plain text."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

PATHS = {
    "contentrewards": re.compile(r"^/c/campaigns/([0-9a-f]{8}-[0-9a-f-]{27})/?$"),
    "vyro": re.compile(r"^/campaigns/([\w-]+)/?$"),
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


def readable(body):
    """False for a login wall or an empty shell."""
    return len(body) > 120 and "$" in body
