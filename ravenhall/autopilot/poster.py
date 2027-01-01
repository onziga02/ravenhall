"""Posts finished clips to your own accounts through Zernio, a posting service you sign up for. Two accounts are free there.

A clip is sent once. If an answer gets lost, RAVENHALL asks what happened instead of sending it again."""
import httpx

from ..core import db, jobs
from ..studio import clips

API = "https://api.zernio.com/v2/"
NAMES = {"TikTok": "tiktok", "Instagram": "instagram", "YouTube": "youtube", "Facebook": "facebook"}  # X costs money there


def web():
    return httpx.Client(base_url=API, timeout=httpx.Timeout(30, read=170, write=170))


def auth():
    """Goes only on calls to Zernio itself, never on the file upload, which goes to its storage."""
    with db.tx() as c:
        key = db.secret(c, "ZERNIO_API_KEY")
    if not key:
        raise jobs.GiveUp("The posting service isn't connected.")
    return {"Authorization": f"Bearer {key}"}


def accounts(http=None):
    """Checks the key, and remembers which of your accounts are linked there. Returns an error message or None."""
    head = auth()
    with http or web() as h:
        r = h.get("accounts", params={"limit": 100}, headers=head)
    if r.status_code in (401, 403):
        return "Zernio didn't accept that key."
    r.raise_for_status()
    name = {v: k for k, v in NAMES.items()}
    found, broken = {}, []
    for a in r.json().get("data", []):
        if a.get("platform") in name:
            if a.get("status") == "connected" and a.get("isActive") and a.get("isEnabled", True) and not a.get("needsReconnection"):
                found.setdefault(name[a["platform"]], a["id"])
            else:
                broken.append(name[a["platform"]])
    with db.tx() as c:
        db.note(c, "poster", dict(user=found, linked=[n for n in NAMES if n in found]))
    if not found:
        return f"The key works, but {broken[0]} needs to be connected again at Zernio." if broken else \
            "The key works, but no social accounts are linked at Zernio yet. Link them there, then press Check again."


def options(platform, text):
    """Public, and labelled as a paid partnership."""
    return {"TikTok": dict(privacyLevel="PUBLIC_TO_EVERYONE", allowComment=True, allowDuet=True, allowStitch=True, commercialContentType="brand_content",
                           contentPreviewConfirmed=True, expressConsentGiven=True),  # you agree to this when you press Start
            "Instagram": dict(shareToFeed=True, isPaidPartnership=True),
            "YouTube": dict(title=title(text), visibility="public", madeForKids=False, isPaidPartnership=True),
            "Facebook": dict(contentType="reel")}[platform]


def upload(h, head, path):
    """Puts the clip in Zernio's storage and returns its address. Nothing is posted by this."""
    r = h.post("media/uploads", headers=head, json=dict(filename="clip.mp4", contentType="video/mp4", size=path.stat().st_size))
    r.raise_for_status()
    up = r.json()
    with path.open("rb") as f:
        h.put(up["uploadUrl"], content=f, headers={"Content-Type": "video/mp4", "Content-Length": str(path.stat().st_size)}).raise_for_status()
    r = h.post(f"media/uploads/{up['id']}/complete", headers=head)
    r.raise_for_status()
    return r.json()["url"]


def send(post, user, http=None):
    """Hands over one clip. Returns 'sent', or the reason it was refused. Silence counts as sent, and is looked into later."""
    head = auth()
    with http or web() as h:
        try:
            url = upload(h, head, clips.path_of(post["clip_id"]))
        except httpx.HTTPStatusError as e:
            return f"Zernio refused the video: {reason(e.response)}"
        except (httpx.HTTPError, KeyError, ValueError):
            return "The posting service could not be reached."
        body = dict(content=post["text"], mediaItems=[dict(type="video", url=url)], publishNow=True, externalId=post["request_id"],
                    platforms=[dict(platform=NAMES[post["platform"]], accountId=user[post["platform"]], platformOptions=options(post["platform"], post["text"]))])
        try:
            r = h.post("posts", json=body, headers={**head, "Idempotency-Key": post["request_id"]})
        except httpx.ConnectError:
            return "The posting service could not be reached."
        except httpx.HTTPError:
            return "sent"
    if 400 <= r.status_code < 500 and r.status_code != 408 and code(r) != "idempotency_conflict":
        return f"Zernio refused it: {reason(r)}"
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


def problem(r):
    try:
        e = r.json().get("error")
    except (ValueError, AttributeError):
        return {}
    return e if isinstance(e, dict) else {"message": e}


def code(r):
    return problem(r).get("code")


def reason(r):
    return str(problem(r).get("message") or r.status_code)[:200]


def status(post, http=None):
    """What became of it: (state, link, note). State is waiting, live, failed or unknown."""
    head = auth()
    with http or web() as h:
        r = h.get("posts", params={"externalId": post["request_id"]}, headers=head)
    if r.status_code != 200:
        return "waiting", None, ""
    found = r.json().get("data") or []
    leg = next((x for p in found for x in p.get("platforms", []) if x.get("platform") == NAMES[post["platform"]]), None)
    if not leg:
        return "unknown", None, ""
    if leg["status"] == "published":
        return "live", leg.get("platformPostUrl"), ""
    if leg["status"] in ("failed", "cancelled"):
        return "failed", None, str((leg.get("error") or {}).get("message") or "no reason given")[:200]
    return "waiting", None, ""
