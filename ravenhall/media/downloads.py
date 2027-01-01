"""Downloads the footage a joined campaign links to. Only file hosts we know, only over https, only videos."""
import html
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..core import config, db, jobs
from . import vault

STATES = {"waiting": "Waiting to download", "downloading": "Downloading", "done": "Downloaded", "failed": "Could not download", "skipped": "Not downloaded"}
HOSTS = ("dropbox.com", "dropboxusercontent.com", "drive.google.com", "docs.google.com", "drive.usercontent.google.com", "googleusercontent.com")
URL = re.compile(r"https?://[^\s<>\"')\]]+")
GB = 1024**3


def on(url, *hosts):
    p = urlsplit(url)
    return p.scheme == "https" and any((p.hostname or "") == h or (p.hostname or "").endswith("." + h) for h in hosts)


def kind(url):
    """What a link leads to: 'doc', 'file', 'folder', 'youtube', or None when we leave it alone."""
    path = urlsplit(url).path
    if on(url, "docs.google.com") and path.startswith("/document/"):
        return "doc"
    if on(url, "drive.google.com"):
        return "folder" if "/folders/" in path else "file" if drive_id(url) else None
    if on(url, "dropbox.com") and re.match(r"/(scl/f[io]|s|sh)/", path):
        return "file"  # a Dropbox folder arrives as one zip file
    if on(url, "youtube.com", "youtu.be"):
        return "youtube"
    return None


def drive_id(url):
    p = urlsplit(url)
    m = re.search(r"/(?:d|folders)/([\w-]{10,})", p.path)
    return m[1] if m else next(iter(parse_qs(p.query).get("id", [])), None)


def direct(url):
    if on(url, "drive.google.com"):
        return f"https://drive.usercontent.google.com/download?id={drive_id(url)}&export=download&confirm=t"
    return re.sub(r"([?&])dl=0\b", r"\1dl=1", url) if re.search(r"[?&]dl=0\b", url) else url + ("&" if "?" in url else "?") + "dl=1"


def client():
    return httpx.Client(headers={"User-Agent": "RavenhallBot/0.1"}, timeout=60)


def follow(http, url, headers=None):
    """Opens a link, checking every redirect stays on a host we know."""
    for _ in range(8):
        if not on(url, *HOSTS):
            raise jobs.GiveUp("The link leads to a site RAVENHALL doesn't download from.")
        r = http.send(http.build_request("GET", url, headers=headers), stream=True)
        if not r.is_redirect:
            return r
        r.close()
        url = urljoin(url, r.headers["location"])
    raise jobs.GiveUp("The link redirects in a loop.")


def small(http, url, limit=2_000_000):
    """The text of a small page."""
    r = follow(http, url)
    try:
        if r.status_code in (401, 403, 404, 410):
            raise jobs.GiveUp("The link isn't open to everyone, or no longer exists.")
        r.raise_for_status()
        data = b""
        for part in r.iter_bytes():
            data += part
            if len(data) > limit:
                raise jobs.GiveUp("The page is too large to read.")
        return data.decode("utf-8", "replace")
    finally:
        r.close()


def collect(c, cid):
    """Queues every footage link in a joined campaign's brief that we haven't seen yet."""
    row = c.execute("SELECT c.state, b.body, b.extra FROM campaigns c JOIN briefs b ON b.campaign_id=c.id WHERE c.id=%s ORDER BY b.version DESC LIMIT 1", (cid,)).fetchone()
    if row and row["state"] == "joined":
        for url in dict.fromkeys(u.rstrip(".,;") for u in URL.findall(row["body"] + "\n" + row["extra"])):
            if kind(url) in ("file", "folder", "youtube"):
                queue(c, cid, url)


def queue(c, cid, url, name=None):
    if kind(url) == "file" and on(url, "drive.google.com"):
        url = f"https://drive.google.com/file/d/{drive_id(url)}/view"  # one spelling, so a video isn't fetched twice
    else:
        url = re.sub(r"[?&]st=\w+", lambda m: "?" if m[0][0] == "?" else "", url).replace("?&", "?")  # Dropbox changes this part each time
    if c.execute("SELECT count(*) n FROM downloads WHERE campaign_id=%s", (cid,)).fetchone()["n"] >= db.settings(c)["max_videos_per_campaign"]:
        return
    new = c.execute("INSERT INTO downloads(campaign_id,url,name) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id", (cid, url, name)).fetchone()
    if new and kind(url) == "youtube":
        c.execute("UPDATE downloads SET state='skipped', error=%s WHERE id=%s",
                  ("YouTube doesn't allow downloads. Ask the campaign for the file, then add it below.", new["id"]))
    elif new:
        start(c, new["id"])


def start(c, did):
    c.execute("UPDATE downloads SET state='waiting', error=NULL WHERE id=%s", (did,))
    jobs.enqueue(c, "get_footage", {"download_id": did}, dedupe=f"get:{did}", lane="media")


def _set(did, **v):
    with db.tx() as c:
        return c.execute(f"UPDATE downloads SET {','.join(k + '=%s' for k in v)} WHERE id=%s RETURNING id", (*v.values(), did)).fetchone()


def get_footage(download_id, http=None):
    with db.tx() as c:
        d = c.execute("SELECT d.*, c.state cstate FROM downloads d JOIN campaigns c ON c.id=d.campaign_id WHERE d.id=%s", (download_id,)).fetchone()
        limit = db.settings(c)["max_video_gb"] * GB
    if not d or d["cstate"] != "joined":
        return
    with http or client() as http:
        if kind(d["url"]) == "folder":
            return _folder(d, http)
        part = config.DATA_DIR / "downloads" / f"{download_id}.part"
        part.parent.mkdir(parents=True, exist_ok=True)
        name = _download(d, http, part, limit)
    if name is None:
        return part.unlink(missing_ok=True)
    try:
        if name.lower().endswith(".zip"):
            _unzip(d, part, limit)
        elif Path(name).suffix.lower() in vault.VIDEO:
            _store(d, part, name)
        else:
            _set(download_id, state="skipped", name=name, error="This file isn't a video.")
            return
        _set(download_id, state="done", name=name)
    finally:
        part.unlink(missing_ok=True)


def _folder(d, http):
    page = BeautifulSoup(small(http, f"https://drive.google.com/embeddedfolderview?id={drive_id(d['url'])}"), "html.parser")
    found = 0
    with db.tx() as c:
        for a in page.find_all("a", href=True):
            name = a.get_text(" ", strip=True)
            if kind(a["href"]) == "folder" or kind(a["href"]) == "file" and any(x in name.lower() for x in vault.VIDEO):
                queue(c, d["campaign_id"], a["href"], name[:200])
                found += 1
    if not found:
        raise jobs.GiveUp("No videos were found in this folder, or it isn't open to everyone.")
    _set(d["id"], state="done", name="Folder")


def _filename(r, url):
    cd = r.headers.get("content-disposition", "")
    m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)', cd, re.I)
    return Path(unquote(html.unescape(m[1].strip() if m else urlsplit(url).path)).replace("\\", "/")).name[:200]


def _download(d, http, part, limit):
    """Downloads to `part`, continuing where it stopped. Returns the file's name, or None when the campaign was removed."""
    have = part.stat().st_size if part.exists() else 0
    r = follow(http, direct(d["url"]), {"Range": f"bytes={have}-"} if have else None)
    try:
        if r.status_code in (401, 403, 404, 410):
            raise jobs.GiveUp("The footage link isn't open to everyone, or no longer exists.")
        if r.status_code == 416:
            part.unlink()
            raise RuntimeError("The file changed while downloading. Starting again.")
        r.raise_for_status()
        if "text/html" in r.headers.get("content-type", ""):
            raise jobs.GiveUp("The footage link opened a web page instead of a file. It may need a login, or its daily download limit is used up.")
        size = r.headers.get("content-length")
        total = int(size) + (have if r.status_code == 206 else 0) if size and "content-encoding" not in r.headers else None
        if r.status_code != 206 or d["total"] and total != d["total"]:
            if r.status_code == 206:
                part.unlink()
                raise RuntimeError("The file changed while downloading. Starting again.")
            have = 0
        if total and total > limit:
            raise jobs.GiveUp(f"This file is {total / GB:.0f} GB, over the {limit // GB} GB limit.")
        if shutil.disk_usage(part.parent).free < (total or 0) - have + vault.SPARE:
            raise jobs.GiveUp("There isn't enough free disk space for this footage.")
        name = _filename(r, d["url"])
        _set(d["id"], state="downloading", name=name, total=total, done=have, error=None)
        told = time.monotonic()
        with open(part, "ab" if have else "wb") as out:
            for chunk in r.iter_bytes(1 << 20):
                out.write(chunk)
                have += len(chunk)
                if have > limit:
                    raise jobs.GiveUp(f"This file is over the {limit // GB} GB limit.")
                if time.monotonic() - told > 3:
                    told = time.monotonic()
                    if not _set(d["id"], done=have):
                        return None
                    if not total and shutil.disk_usage(part.parent).free < vault.SPARE:
                        raise jobs.GiveUp("There isn't enough free disk space for this footage.")
                    jobs.stop_if_paused()
        if total and have != total:
            raise RuntimeError("The download stopped early.")
        _set(d["id"], done=have)
        return name
    finally:
        r.close()


def _store(d, src, name):
    """Moves a finished video into the vault."""
    folder = config.DATA_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    stored = uuid.uuid4().hex + Path(name).suffix.lower()
    shutil.move(src, folder / stored)
    with db.tx() as c:
        if not c.execute("SELECT 1 FROM campaigns WHERE id=%s", (d["campaign_id"],)).fetchone():
            (folder / stored).unlink()
            return
        vault.register(c, d["campaign_id"], name, f"upload:{stored}", (folder / stored).stat().st_size,
                       f"The campaign's own footage link: {d['url']}", "Scout")


def _unzip(d, part, limit):
    with db.tx() as c:
        most = db.settings(c)["max_videos_per_campaign"]
    try:
        with zipfile.ZipFile(part) as z:
            inside = [i for i in z.infolist() if not i.is_dir() and Path(i.filename).suffix.lower() in vault.VIDEO
                      and not Path(i.filename).name.startswith("._")][:most]
            if not inside:
                raise jobs.GiveUp("No videos were found in this folder.")
            for i in inside:
                if i.file_size > limit or shutil.disk_usage(part.parent).free < i.file_size + vault.SPARE:
                    raise jobs.GiveUp("A video in this folder is too large, or the disk is nearly full.")
                tmp = part.with_suffix(".video")
                with z.open(i) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out, 4 << 20)
                _store(d, tmp, Path(i.filename).name)
    except zipfile.BadZipFile as e:
        raise jobs.GiveUp("The downloaded folder could not be opened.") from e
