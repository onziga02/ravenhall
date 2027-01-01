"""The accountant: views, decisions, payouts and costs.

Three kinds of money never mix: estimated (worked out from views), approved (the campaign accepted the post) and paid (you recorded it arriving)."""
import csv
import io
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from psycopg.types.json import Jsonb

from ..core import db
from ..judge.score import FEES

KINDS = {"payout": "Payout received", "cost": "Cost", "correction": "Payout taken back"}
TRACK_DAYS = 45  # Content Rewards normally counts views for 30 days after submission


def terms(facts, platform, source_key):
    """The pay terms for one post, saved when you submit it, because a later change only applies to new posts."""
    rates = facts.get("rates") or {}
    return dict(rate=rates.get(platform, rates.get("any")), min_views=facts.get("min_views"), fee=FEES.get(source_key, 0),
                min_payout=(facts.get("min_payouts") or {}).get(platform, facts.get("min_payout")),
                max_payout=(facts.get("max_payouts") or {}).get(platform, facts.get("max_payout")))


def estimate(t, views):
    """What a post should earn at these views after the site's fee, or None when it can't be worked out, as with prize pools."""
    if not t or not t.get("rate") or views is None:
        return None
    gross = t["rate"] * views / 1000
    if views < (t.get("min_views") or 0) or gross < (t.get("min_payout") or 0):
        return 0.0
    return round(min(gross, t.get("max_payout") or gross) * (1 - (t.get("fee") or 0)), 2)


def amount(text):
    """Dollars from what you typed, or None."""
    try:
        v = Decimal(re.sub(r"[\s,$]", "", text))
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v.is_finite() and 0 < v < 1_000_000 else None


# ---- what you record ------------------------------------------------------------------------------------------------

def set_views(c, pid, views, source="You"):
    """Returns an error message or None."""
    p = c.execute("SELECT state,views FROM posts WHERE id=%s FOR UPDATE", (pid,)).fetchone()
    if not p or p["state"] != "submitted":
        return "Views can be added once the link is submitted."
    if not 0 <= views <= 5_000_000_000:
        return "Write the views as a whole number."
    c.execute("UPDATE posts SET views=%s, views_at=now() WHERE id=%s", (views, pid))
    c.execute("INSERT INTO view_log(post_id,views,source) VALUES(%s,%s,%s)", (pid, views, source))


def count(text):
    """A view count as people write it: 12,500 or 12.5k."""
    m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*([kKmM]?)\s*", text)
    return round(float(m[1].replace(",", "")) * {"k": 1e3, "m": 1e6}.get(m[2].lower(), 1)) if m else None


def set_many(form):
    """Views for several posts at once. `form` is {post id: text}; empty boxes are skipped. Returns (saved, error)."""
    saved = 0
    with db.tx() as c:
        for pid, text in form.items():
            if not text.strip():
                continue
            v = count(text)
            if v is None:
                return saved, f"“{text[:20]}” isn't a view count. The ones before it were saved."
            if err := set_views(c, pid, v):
                return saved, err
            saved += 1
    return saved, None


def review(pid, result, why=""):
    """The campaign's decision on a post: approved, rejected or waiting."""
    if result not in ("approved", "rejected", "waiting"):
        return "That isn't possible."
    if result == "rejected" and len(why.strip()) < 3:
        return "Write the reason the campaign gave, so RAVENHALL can learn from it. If it gave none, write “none given”."
    with db.tx() as c:
        r = c.execute("UPDATE posts SET review=%s, review_note=%s, reviewed_at=now() WHERE id=%s AND state='submitted' RETURNING clip_id,platform", (result, why.strip()[:500], pid)).fetchone()
        if not r:
            return "Submit the link first."
        row = c.execute("SELECT m.title,f.campaign_id FROM clips k JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id WHERE k.id=%s", (r["clip_id"],)).fetchone()
        db.log(c, "You", f"The campaign's decision on {r['platform']}, {row['title']}: {result}" + (f" ({why.strip()[:200]})" if why.strip() else ""), row["campaign_id"])


def record(kind, text, campaign_id=None, post_id=None, on=None, note=""):
    """Writes one line in the books. Returns an error message or None."""
    value, on = amount(text), on or date.today()
    if kind not in KINDS:
        return "Choose what this money is."
    if value is None:
        return "Write the amount in US dollars, such as 12.50."
    if not date(2020, 1, 1) <= on <= date.today() + timedelta(days=1):
        return "Check the date."
    with db.tx() as c:
        if post_id:
            p = c.execute("SELECT f.campaign_id FROM posts p JOIN clips k ON k.id=p.clip_id JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id "
                          "WHERE p.id=%s AND p.state='submitted'", (post_id,)).fetchone()
            if not p:
                return "That post isn't submitted."
            campaign_id = p["campaign_id"]
        if campaign_id and not c.execute("SELECT 1 FROM campaigns WHERE id=%s", (campaign_id,)).fetchone():
            return "That campaign no longer exists."
        c.execute("INSERT INTO money(kind,amount,on_date,campaign_id,post_id,note) VALUES(%s,%s,%s,%s,%s,%s)", (kind, value, on, campaign_id, post_id, note.strip()[:300]))
        db.log(c, "You", f"{KINDS[kind]}: ${value:,.2f}", campaign_id)


def remove(mid):
    with db.tx() as c:
        r = c.execute("DELETE FROM money WHERE id=%s RETURNING *", (mid,)).fetchone()
        if r:
            db.log(c, "You", f"Removed a line from the books: {KINDS[r['kind']]}, ${r['amount']:,.2f}", r["campaign_id"])


def says(text):
    """What the site says it has paid you in total, to compare with your own records."""
    v = amount(text) if text.strip() not in ("0", "$0", "0.00") else Decimal(0)
    if v is None:
        return "Write the total in US dollars."
    with db.tx() as c:
        db.note(c, "site_total", dict(amount=float(v), on=date.today().isoformat()))


# ---- what it adds up to ---------------------------------------------------------------------------------------------

POSTS = ("SELECT p.id, p.platform, p.url, p.views, p.views_at, p.review, p.review_note, p.terms, p.submitted_at, p.clip_id, m.title, c.id cid, c.title campaign, c.no_post, "
         "coalesce((SELECT sum(CASE WHEN kind='payout' THEN amount ELSE -amount END) FROM money WHERE post_id=p.id AND kind<>'cost'),0)::float paid "
         "FROM posts p JOIN clips k ON k.id=p.clip_id JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id JOIN campaigns c ON c.id=f.campaign_id WHERE p.state='submitted' ")


def _blank(**k):
    return dict(posts=0, views=0, estimated=0.0, approved=0.0, paid=0.0, costs=0.0, rejected=0, unknown=0, **k)


def _close(g):
    """Money approved but not yet paid, and the profit, which counts only money that arrived."""
    g["awaiting"] = round(max(0.0, g["approved"] - g["paid"]), 2)
    g["profit"] = round(g["paid"] - g["costs"], 2)
    for k in ("estimated", "approved", "paid", "costs"):
        g[k] = round(g[k], 2)
    return g


def books(c):
    """Totals, and the same by campaign and by platform."""
    posts = c.execute(POSTS + "ORDER BY p.submitted_at DESC").fetchall()
    total, camps, places, clips = _blank(), {}, {}, {}
    for p in posts:
        p["worth"] = estimate(p["terms"], p["views"])
        for g in (total, camps.setdefault(p["cid"], _blank(title=p["campaign"], id=p["cid"])), places.setdefault(p["platform"], _blank(title=p["platform"])),
                  clips.setdefault(p["clip_id"], _blank(title=p["title"], clip=p["clip_id"]))):
            g["posts"] += 1
            g["views"] += p["views"] or 0
            if p["review"] == "rejected":
                g["rejected"] += 1
            elif p["worth"] is None:
                g["unknown"] += 1
            else:
                g["approved" if p["review"] == "approved" else "estimated"] += p["worth"]
        places[p["platform"]]["paid"] += p["paid"]
        clips[p["clip_id"]]["paid"] += p["paid"]
    for r in c.execute("SELECT campaign_id cid, c.title, kind, sum(amount)::float s FROM money LEFT JOIN campaigns c ON c.id=campaign_id GROUP BY 1,2,3").fetchall():
        for g in (total, camps.setdefault(r["cid"], _blank(title=r["title"] or "Not tied to a campaign", id=r["cid"]))):
            if r["kind"] == "cost":
                g["costs"] += r["s"]
            else:
                g["paid"] += r["s"] if r["kind"] == "payout" else -r["s"]
    ai = float(c.execute("SELECT coalesce(sum(cost_usd),0) s FROM ai_usage").fetchone()["s"])
    total["costs"] += ai
    for g in [*camps.values(), *places.values(), *clips.values()]:
        _close(g)
    _close(total)
    # one campaign's extra payout must not hide money another campaign still owes
    total["awaiting"] = round(sum(g["awaiting"] for g in camps.values()), 2)
    due = [p for p in posts if p["review"] != "rejected" and p["submitted_at"].date() >= date.today() - timedelta(days=TRACK_DAYS)]
    site = c.execute("SELECT value v FROM settings WHERE key='site_total'").fetchone()
    return dict(total=total, ai=round(ai, 2), campaigns=sorted(camps.values(), key=lambda g: (-g["profit"], -g["awaiting"], g["title"])),
                platforms=sorted(places.values(), key=lambda g: -g["views"]), clips=sorted(clips.values(), key=lambda g: (-g["paid"], -g["approved"], -g["views"]))[:50], posts=posts, due=due,
                lines=c.execute("SELECT m.*, c.title FROM money m LEFT JOIN campaigns c ON c.id=m.campaign_id ORDER BY on_date DESC, m.id DESC LIMIT 100").fetchall(),
                site={**site["v"], "gap": round(site["v"]["amount"] - total["paid"], 2)} if site else None)


def stale(c):
    """How many posts still being counted have no views from the last 3 days."""
    return c.execute("SELECT count(*) n FROM posts WHERE state='submitted' AND review<>'rejected' AND submitted_at BETWEEN now()-make_interval(days=>%s) AND now()-interval '1 day' "
                     "AND coalesce(views_at,'-infinity') < now()-interval '3 days'", (TRACK_DAYS,)).fetchone()["n"]


def sheet(c):
    """Every post and every money line as one CSV file."""
    out = io.StringIO()
    w = csv.writer(out)
    safe = lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else v  # a spreadsheet must not run it as a formula
    w.writerow(["date", "type", "campaign", "platform", "item", "link", "views", "decision", "estimated_usd", "recorded_usd", "note"])
    for p in c.execute(POSTS + "ORDER BY p.submitted_at").fetchall():
        w.writerow(map(safe, [p["submitted_at"].date().isoformat(), "post", p["campaign"], p["platform"], p["title"], p["url"], p["views"], p["review"], estimate(p["terms"], p["views"]), None, p["review_note"]]))
    for m in c.execute("SELECT m.*, c.title FROM money m LEFT JOIN campaigns c ON c.id=m.campaign_id ORDER BY on_date, m.id").fetchall():
        sign = 1 if m["kind"] == "payout" else -1
        w.writerow([safe(x) if isinstance(x, str) else x for x in [m["on_date"].isoformat(), m["kind"], m["title"], None, None, None, None, None, None, sign * m["amount"], m["note"]]])
    return out.getvalue()


# ---- YouTube's official view counts ---------------------------------------------------------------------------------

def youtube_id(url):
    m = re.search(r"(?:shorts/|v=|youtu\.be/)([\w-]{6,})", url or "")
    return m[1] if m else None


def youtube_views(http=None):
    """Reads view counts through YouTube's official service, when a key is set. Other platforms have no open equivalent."""
    import httpx

    from ..core import config
    with db.tx() as c:
        rows = c.execute("SELECT id,url FROM posts WHERE platform='YouTube' AND state='submitted' AND url IS NOT NULL AND submitted_at>now()-make_interval(days=>%s)", (TRACK_DAYS,)).fetchall()
    ids = {youtube_id(r["url"]): r["id"] for r in rows if youtube_id(r["url"])}
    with http or httpx.Client(timeout=30) as http:
        for i in range(0, len(ids), 50):
            # the key goes in a header, so it can't end up in an error message with the address
            r = http.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "statistics", "id": ",".join(list(ids)[i:i + 50])}, headers={"X-Goog-Api-Key": config.YOUTUBE_API_KEY})
            r.raise_for_status()
            with db.tx() as c:
                for v in r.json().get("items", []):
                    if v["id"] in ids and "viewCount" in v.get("statistics", {}):
                        set_views(c, ids[v["id"]], int(v["statistics"]["viewCount"]), "YouTube")
