"""Posts finished clips to your own accounts through Upload-Post, a posting service you sign up for.

A clip is sent once. If an answer gets lost, RAVENHALL asks what happened instead of sending it again."""
import httpx

from ..core import db, jobs
from ..studio import clips

API = "https://api.upload-post.com/api/"
NAMES = {"TikTok": "tiktok", "Instagram": "instagram", "YouTube": "youtube", "Facebook": "facebook", "X": "x"}


def web(key):
    return httpx.Client(base_url=API, timeout=httpx.Timeout(30, read=170, write=170), headers={"Authorization": f"Apikey {key}"})


def client():
    with db.tx() as c:
        key = db.secret(c, "UPLOAD_POST_KEY")
    if not key:
        raise jobs.GiveUp("The posting service isn't connected.")
    return web(key)


def accounts(http=None):
    """Checks the key, and remembers which of your accounts are linked there. Returns an error message or None."""
    with http or client() as h:
        r = h.get("uploadposts/users")
    if r.status_code in (401, 403):
        return "Upload-Post didn't accept that key."
    r.raise_for_status()
    found = [(p.get("username"), [n for n, k in NAMES.items() if (p.get("social_accounts") or {}).get(k)]) for p in r.json().get("profiles", [])]
    user, linked = max(found, key=lambda x: len(x[1]), default=(None, []))
    with db.tx() as c:
        db.note(c, "poster", dict(user=user, linked=linked))
    return None if linked else "The key works, but no social accounts are linked at Upload-Post yet. Link them there, then press Check again."


def send(post, user, http=None):
    """Hands over one clip. Returns 'sent', or the reason it was refused. Silence counts as sent, and is looked into later."""
    text, name = post["text"], NAMES[post["platform"]]
    data = {"user": user, "platform[]": name, "title": text, "description": text, "async_upload": "true", "request_id": post["request_id"], "paid_partnership": "true"}
    data |= {"tiktok": {"privacy_level": "PUBLIC_TO_EVERYONE", "post_mode": "DIRECT_POST", "brand_content_toggle": "true"}, "instagram": {"media_type": "REELS", "instagram_paid_partnership": "true"},
             "youtube": {"youtube_title": title(text), "youtube_description": text, "privacyStatus": "public", "hasPaidProductPlacement": "true"},
             "facebook": {"facebook_media_type": "REELS", "facebook_description": text}}.get(name, {})
    with http or client() as h, clips.path_of(post["clip_id"]).open("rb") as f:
        try:
            r = h.post("upload", data=data, files={"video": ("clip.mp4", f, "video/mp4")}, headers={"Idempotency-Key": post["request_id"]})
        except httpx.ConnectError:
            return "The posting service could not be reached."
        except httpx.HTTPError:
            return "sent"
    if 400 <= r.status_code < 500 and r.status_code not in (408, 409):
        return f"Upload-Post refused it: {reason(r)}"
    return "sent"


def title(text):
    """A YouTube title: the first line without tags, at most 100 characters."""
    words = [w for w in text.split("\n")[0].split() if not w.startswith("#")]
    out = ""
    for w in words:
        if len(out) + len(w) + 1 > 95:
            break
        out = f"{out} {w}".strip()
    return (out or "Clip").replace("<", "").replace(">", "")


def reason(r):
    try:
        d = r.json()
        return str(d.get("message") or d.get("error") or d.get("detail") or r.status_code)[:200]
    except ValueError:
        return str(r.status_code)


def status(post, http=None):
    """What became of it: (state, link, note). State is waiting, live, failed or unknown."""
    with http or client() as h:
        r = h.get("uploadposts/status", params={"request_id": post["request_id"]})
    if r.status_code == 404:
        return "unknown", None, ""
    if r.status_code != 200:
        return "waiting", None, ""
    d = r.json()
    res = d.get("results") or []
    res = list(res.values()) if isinstance(res, dict) else res
    mine = next((x for x in res if x.get("platform") in (None, NAMES[post["platform"]])), None)
    notes = "; ".join(map(str, d.get("warnings") or []))[:300]
    if mine and (mine.get("post_url") or mine.get("url")) and mine.get("success", True):
        return "live", mine.get("post_url") or mine.get("url"), notes
    if d.get("status") not in ("completed", "failed"):
        return "waiting", None, ""
    if mine and mine.get("success"):
        return "live", None, notes
    if mine:
        return "failed", None, str(mine.get("error") or mine.get("message") or "no reason given")[:200]
    return "unknown", None, ""
