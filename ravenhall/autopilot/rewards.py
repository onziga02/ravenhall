"""Content Rewards' own service for creators: submits your links and reads views, decisions and payouts.

You sign in once on their site and choose what to allow. It can't join campaigns or withdraw money."""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
from psycopg.types.json import Jsonb

from ..core import db, jobs

MCP = "https://mcp.contentrewards.com/mcp"
AUTH = "https://id.contentrewards.com/oauth2/"
BACK = "http://localhost:8000/connect/callback"
SCOPE = "org:read campaigns:read submissions:read earnings:read my_submissions:write"
SOON = {"timeout", "service_unavailable", "rate_limited", "internal_error"}  # worth trying again with the same key


class SignedOut(jobs.GiveUp):
    pass


class Refused(Exception):
    def __init__(self, code, detail):
        super().__init__(detail or code)
        self.code = code


def _web(http=None):
    return http or httpx.Client(timeout=60)


def _load(c, lock=False):
    r = c.execute("SELECT value v FROM secrets WHERE key='rewards'" + (" FOR UPDATE" if lock else "")).fetchone()
    return json.loads(r["v"]) if r else {}


def connected(c):
    """True when signed in and allowed to submit."""
    s = _load(c)
    return bool(s.get("refresh")) and "my_submissions:write" in s.get("scope", "")


def start(http=None):
    """The address where you sign in. Registers this copy of RAVENHALL the first time."""
    with db.tx() as c:
        s = _load(c, True)
        if not s.get("client_id"):
            with _web(http) as h:
                r = h.post(AUTH + "register", json={"client_name": "My clip desk", "redirect_uris": [BACK], "grant_types": ["authorization_code", "refresh_token"],
                                                    "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": SCOPE})
            if r.status_code not in (200, 201):
                raise jobs.GiveUp(f"Content Rewards didn't accept the connection ({r.status_code}). Try again later.")
            s["client_id"] = r.json()["client_id"]
        s |= dict(state=secrets.token_urlsafe(32), verifier=secrets.token_urlsafe(64), until=time.time() + 600)
        db.set_secret(c, "rewards", json.dumps(s))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(s["verifier"].encode()).digest()).rstrip(b"=").decode()
    return AUTH + "authorize?" + urlencode(dict(response_type="code", client_id=s["client_id"], redirect_uri=BACK, scope=SCOPE, state=s["state"],
                                               code_challenge=challenge, code_challenge_method="S256", resource=MCP))


def finish(code, state, http=None):
    """Comes back from the sign-in page. Returns an error message or None."""
    with db.tx() as c:
        s = _load(c, True)
        want = s.pop("state", None)
        if not want or not secrets.compare_digest(want.encode(), state.encode()) or time.time() > s.get("until", 0):
            return "That sign-in has expired. Start it again from the Autopilot page."
        verifier = s.pop("verifier")
        db.set_secret(c, "rewards", json.dumps(s))
    if not code:
        return "The sign-in was cancelled."
    with _web(http) as h:
        r = h.post(AUTH + "token", data=dict(grant_type="authorization_code", code=code, client_id=s["client_id"], redirect_uri=BACK, code_verifier=verifier, resource=MCP))
    if r.status_code != 200:
        return "Content Rewards didn't complete the sign-in. Try again."
    with db.tx() as c:
        _keep(c, s, r.json())
        db.log(c, "You", "Connected Content Rewards")
        ok = connected(c)
    return None if ok else "You're signed in, but without permission to submit. Connect again and choose Read and write."


def _keep(c, s, t):
    s |= dict(access=t["access_token"], refresh=t.get("refresh_token") or s.get("refresh"), scope=t.get("scope") or s.get("scope") or SCOPE, expires=time.time() + t.get("expires_in", 600) - 60)
    db.set_secret(c, "rewards", json.dumps(s))
    return s


def forget():
    with db.tx() as c:
        s = _load(c, True)
        db.set_secret(c, "rewards", json.dumps({"client_id": s["client_id"]} if s.get("client_id") else {}))
        db.log(c, "You", "Disconnected Content Rewards")


def token(h):
    """A working access token. Each refresh token works once, so the row stays locked while it is swapped."""
    lost = False
    with db.tx() as c:
        s = _load(c, True)
        if not s.get("refresh"):
            raise SignedOut("Content Rewards isn't connected.")
        if s.get("expires", 0) > time.time():
            return s["access"]
        r = h.post(AUTH + "token", data=dict(grant_type="refresh_token", refresh_token=s["refresh"], client_id=s["client_id"], resource=MCP))
        if r.status_code == 200:
            return _keep(c, s, r.json())["access"]
        if r.status_code in (400, 401):
            db.set_secret(c, "rewards", json.dumps({"client_id": s["client_id"]}))
            db.log(c, "Autopilot", "Content Rewards ended the sign-in. Connect it again on the Autopilot page.")
            lost = True
    if lost:
        raise SignedOut("Content Rewards ended the sign-in. Connect it again on the Autopilot page.")
    raise jobs.Later(f"Content Rewards' sign-in service is not answering ({r.status_code}).", 5)


class Client:
    def __init__(self, http=None):
        self.h, self.n, self.extra, self.tools = _web(http), 0, {}, None

    def __enter__(self):
        self._rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "clip-desk", "version": "1"}})
        self.extra["MCP-Protocol-Version"] = "2025-11-25"
        self._rpc("notifications/initialized", None)
        return self

    def __exit__(self, *_):
        self.h.close()

    def _rpc(self, method, params):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            self.n += 1
            body |= {"id": self.n, "params": params}
        r = self.h.post(MCP, json=body, headers={"Authorization": f"Bearer {token(self.h)}", "Accept": "application/json, text/event-stream", **self.extra})
        if r.status_code in (429, 503):
            raise jobs.Later("Content Rewards asked RAVENHALL to wait.", max(1, round(int(r.headers.get("retry-after", "60") or 60) / 60)) if r.headers.get("retry-after", "60").isdigit() else 1)
        if r.status_code >= 400:
            raise RuntimeError(f"Content Rewards answered {r.status_code}.")
        if sid := r.headers.get("mcp-session-id"):
            self.extra["Mcp-Session-Id"] = sid
        if params is None or not r.content:
            return None
        if "event-stream" in r.headers.get("content-type", ""):
            found = [json.loads(l[5:]) for l in r.text.splitlines() if l.startswith("data:") and l[5:].strip()]
            out = next(x for x in found if x.get("id") == self.n)
        else:
            out = r.json()
        if "error" in out:
            raise Refused(str(out["error"].get("code")), out["error"].get("message"))
        return out["result"]

    def schema(self, tool):
        if self.tools is None:
            self.tools, cursor = {}, None
            while True:
                r = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
                self.tools |= {t["name"]: t.get("inputSchema") or {} for t in r["tools"]}
                cursor = r.get("nextCursor")
                if not cursor:
                    break
        if tool not in self.tools:
            raise Refused("no_tool", "Content Rewards doesn't offer this to your sign-in. Connect again and choose Read and write.")
        return self.tools[tool]

    def call(self, tool, **args):
        r = self._rpc("tools/call", {"name": tool, "arguments": args})
        data = r.get("structuredContent")
        if data is None:
            words = "".join(x.get("text", "") for x in r.get("content", []))
            try:
                data = json.loads(words)
            except ValueError:
                data = {"detail": words[:300]}
        if r.get("isError"):
            e = data.get("error") if isinstance(data.get("error"), dict) else data
            raise Refused(str(e.get("code") or "refused"), str(e.get("detail") or e.get("message") or "")[:300])
        return data

    def every(self, tool, why, most=20):
        """All rows of a list, page by page."""
        cursor = None
        for _ in range(most):
            page = self.call(tool, intent=why, **({"cursor": cursor} if cursor else {}))
            yield from page.get("data") or next((v for v in page.values() if isinstance(v, list)), [])
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                return

    def submit(self, campaign, url, key):
        """Submits one of your posts. The names of the boxes are read from the service, so a small change there doesn't break this."""
        s = self.schema("create_my_submission")
        have = s.get("properties", {})
        boxes = {"campaign": campaign, "campaign_id": campaign, "url": url, "post_url": url, "link": url, "idempotency_key": key, "intent": "Submit my own post to a campaign I joined"}
        args = {k: v for k, v in boxes.items() if k in have}
        if set(s.get("required", [])) - set(args) or not {"campaign", "campaign_id"} & set(args) or not {"url", "post_url", "link"} & set(args):
            raise Refused("changed", "Content Rewards changed its submission form.")
        return self.call("create_my_submission", **args)


def cents(m):
    """Dollars from {value, currency}, or None for another currency."""
    return m["value"] / 100 if isinstance(m, dict) and m.get("value") is not None and str(m.get("currency", "usd")).lower() == "usd" else None


# ---- keeping the books in step --------------------------------------------------------------------------------------

def sync(http=None):
    """Brings in your campaigns, views, decisions and payouts."""
    with Client(http) as cr:
        camps = list(cr.every("list_my_campaigns", "See which campaigns I joined"))
        subs = list(cr.every("list_my_submissions", "See views and decisions on my posts"))
        pays = list(cr.every("list_my_payouts", "Record my payouts"))
    with db.tx() as c:
        _campaigns(c, camps)
        _submissions(c, subs)
        _payouts(c, pays, {s.get("id"): s.get("post", {}).get("url") for s in subs})
        db.note(c, "rewards_sync", time.time())


def _campaigns(c, camps):
    ours = c.execute("SELECT id,external_id,title FROM campaigns WHERE source_key='contentrewards'").fetchall()
    c.execute("UPDATE campaigns SET cr_live=false WHERE cr_live")
    for x in camps:
        words = json.dumps(x).lower()
        hit = [o for o in ours if o["external_id"].lower() in words or len(h := o["external_id"].replace("-", "").lower()) == 32 and h in words]
        if not hit:
            name = str(x.get("title") or x.get("name") or "").strip().lower()
            hit = [o for o in ours if name and o["title"].strip().lower() == name]
            if sum(str(y.get("title") or y.get("name") or "").strip().lower() == name for y in camps) > 1:
                hit = []
        if len(hit) == 1:
            c.execute("UPDATE campaigns SET cr_id=%s, cr_live=%s WHERE id=%s", (x["id"], x.get("status") in (None, "active"), hit[0]["id"]))


def _find(c, url):
    from ..publishing import desk
    for p in desk.LINKS:
        if link := desk.clean_link(p, url or ""):
            return c.execute("SELECT p.*, f.campaign_id FROM posts p JOIN clips k ON k.id=p.clip_id JOIN moments m ON m.id=k.moment_id JOIN footage f ON f.id=m.footage_id WHERE p.url=%s", (link,)).fetchone()


def _submissions(c, subs):
    from ..money import books
    from ..publishing import desk
    for s in subs:
        p = _find(c, (s.get("post") or {}).get("url"))
        if not p or p["state"] not in ("posted", "submitted"):
            continue
        if p["state"] == "posted":
            desk.mark_submitted(c, p["id"], "Content Rewards")
        if isinstance(v := s["post"].get("views"), int):
            books.set_views(c, p["id"], v, "Content Rewards")
        new = {"approved": "approved", "rejected": "rejected"}.get(s.get("status"), "waiting")
        if new != p["review"]:
            note = str(s.get("review_comment") or ("No reason was given" if new == "rejected" else ""))[:500]
            c.execute("UPDATE posts SET review=%s, review_note=%s, reviewed_at=now() WHERE id=%s", (new, note, p["id"]))
            db.log(c, "Content Rewards", f"Decision on the {p['platform']} post: {new}" + (f" ({note[:200]})" if note else ""), p["campaign_id"])
        if s.get("flagged"):
            c.execute("UPDATE posts SET flagged=true WHERE id=%s", (p["id"],))


def _payouts(c, pays, urls):
    for x in pays:
        ref, value = x.get("id"), cents(x.get("amount"))
        if not ref or not value or x.get("status") not in ("paid", "reversed"):
            continue
        kind, known = "payout", c.execute("SELECT 1 FROM money WHERE ref=%s", (ref,)).fetchone()
        if x["status"] == "reversed":
            if not known:
                continue  # it never reached you
            kind, ref = "correction", ref + ":back"
            known = c.execute("SELECT 1 FROM money WHERE ref=%s", (ref,)).fetchone()
        if known:
            continue
        sub = x.get("submission")
        p = _find(c, urls.get(sub.get("id") if isinstance(sub, dict) else sub))
        camp = x.get("campaign")
        camp = c.execute("SELECT id FROM campaigns WHERE cr_id=%s", (camp.get("id") if isinstance(camp, dict) else camp,)).fetchone()
        day = str(x.get("paid_at") or x.get("updated_at") or x.get("created_at") or "")[:10] or None
        # if you already typed this payout in, that line is kept instead of adding a second one
        if p and c.execute("UPDATE money SET ref=%s WHERE id=(SELECT id FROM money WHERE ref IS NULL AND kind=%s AND post_id=%s AND amount=%s LIMIT 1) RETURNING 1", (ref, kind, p["id"], value)).fetchone():
            continue
        c.execute("INSERT INTO money(kind,amount,on_date,campaign_id,post_id,note,ref) VALUES(%s,%s,coalesce(%s::date,current_date),%s,%s,'From Content Rewards',%s)",
                  (kind, value, day, p["campaign_id"] if p else camp and camp["id"], p and p["id"], ref))
