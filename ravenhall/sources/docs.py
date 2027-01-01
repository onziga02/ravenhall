"""Turns a Google Doc's web version into plain text, keeping table columns apart."""
import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from ..media import downloads

BLOCKS = ["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "br"]
DONT = re.compile(r"❌|🚫|⛔|\b(not|don'?t|never|avoid|won'?t|banned|prohibited)\b", re.I)
DO = re.compile(r"✅|✔|\b(must|do|always|required|dos)\b", re.I)


def _lines(node):
    for b in node.find_all(BLOCKS):
        b.append("\n") if b.name != "br" else b.replace_with("\n")
    return [x for x in (re.sub(r"\s+", " ", l).strip() for l in node.get_text().replace("’", "'").splitlines()) if x]


def _column(lines):
    """One column of a do / don't table, with each line saying which side it belongs to."""
    head, mark = lines[0], ""
    if len(head) <= 60:
        mark = "Do not: " if DONT.search(head) else "You must: " if DO.search(head) else ""
    return [head] + [mark + l for l in lines[1:]]


def _table(t):
    rows = [[_lines(cell) for cell in r.find_all(["td", "th"], recursive=False)] for r in t.find_all("tr")]
    rows = [r for r in rows if any(r)]
    out = []
    while rows:
        r = rows.pop(0)
        heads = [x[0] if x else "" for x in r]
        if len(r) > 1 and any(DONT.search(h) and len(h) <= 60 for h in heads) and any(DO.search(h) and not DONT.search(h) and len(h) <= 60 for h in heads):
            for i in range(len(r)):
                col = list(r[i])
                for other in rows:
                    col += other[i] if i < len(other) else []
                out += _column(col) if col else []
            break
        out += [l for cell in r for l in cell]
    return out


def text(html):
    s = BeautifulSoup(html, "html.parser")
    for t in s(["style", "script", "img", "head"]):
        t.decompose()
    for a in s.find_all("a", href=True):
        q = parse_qs(urlsplit(a["href"]).query).get("q", [a["href"]])[0]
        if downloads.kind(q) in ("file", "folder") and q not in a.get_text():
            a.append(f" {q} ")
    for t in reversed(s.find_all("table")):  # the innermost first
        t.replace_with(BeautifulSoup("".join(f"<p>{x.replace('&', '&amp;').replace('<', '&lt;')}</p>" for x in _table(t)), "html.parser"))
    return "\n".join(_lines(s))
