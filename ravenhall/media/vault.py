"""The footage vault: keeps each video tied to the one campaign that allowed it."""
import hashlib
import shutil
import uuid
from pathlib import Path

from ..core import config, db, jobs
from . import ff

VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts"}
STATES = {"checking": "Checking the file", "listening": "Turning speech into text", "blocked": "Waiting for your answers",
          "finding": "Looking for moments", "ready": "Ready to review", "failed": "Stopped"}
SPARE = 2 * 1024**3  # always leave 2 GB free


def inbox():
    """Videos waiting in the footage folder."""
    if not config.INBOX_DIR.is_dir():
        return []
    return sorted((dict(name=p.name, size=p.stat().st_size) for p in config.INBOX_DIR.iterdir()
                   if p.is_file() and not p.is_symlink() and p.suffix.lower() in VIDEO), key=lambda f: f["name"].lower())


def path_of(f) -> Path:
    where, name = f["location"].split(":", 1)
    return (config.INBOX_DIR if where == "inbox" else config.DATA_DIR / "uploads") / name


def source(f) -> Path:
    """The file, after checking it is still the one we were given."""
    p = path_of(f)
    if not p.is_file():
        raise jobs.GiveUp("The video file is missing. Put it back in the footage folder, then try again.")
    if p.stat().st_size != f["size"]:
        raise jobs.GiveUp("The video file has changed since you added it. Remove it here and add it again.")
    return p


def get(c, fid):
    return c.execute("SELECT * FROM footage WHERE id=%s", (fid,)).fetchone()


def add(campaign_id, permission, inbox_name=None, upload=None):
    """Returns (footage id, None) or (None, error message). `upload` is (file name, file object, size)."""
    permission = permission.strip()
    if len(permission) < 5:
        return None, "Say where the campaign gave you this footage."
    with db.tx() as c:
        row = c.execute("SELECT state FROM campaigns WHERE id=%s", (campaign_id,)).fetchone()
    if not row or row["state"] != "joined":
        return None, "Footage can only be added to a campaign you have joined."
    if inbox_name:
        match = next((f for f in inbox() if f["name"] == inbox_name), None)  # only names we listed are accepted
        if not match:
            return None, "That file is no longer in the footage folder."
        name, location, size = match["name"], f"inbox:{match['name']}", match["size"]
    elif upload and upload[0]:
        name, fh, size = Path(upload[0].replace("\\", "/")).name, upload[1], upload[2]
        if Path(name).suffix.lower() not in VIDEO:
            return None, "That file type isn't supported. Use MP4, MOV, MKV, WEBM, M4V, AVI or TS."
        folder = config.DATA_DIR / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < size + SPARE:
            return None, "There isn't enough free disk space for this video."
        stored = uuid.uuid4().hex + Path(name).suffix.lower()
        with open(folder / stored, "wb") as out:
            shutil.copyfileobj(fh, out, 4 << 20)
        location, size = f"upload:{stored}", (folder / stored).stat().st_size
    else:
        return None, "Choose a video first."
    with db.tx() as c:
        new = register(c, campaign_id, name, location, size, permission, "You")
    return (new, None) if new else (None, "That video is already in this campaign.")


def register(c, campaign_id, name, location, size, permission, actor):
    """Records a stored video and starts work on it. Returns its id, or None when the campaign already has it."""
    new = c.execute("INSERT INTO footage(campaign_id,name,location,size,permission) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                    (campaign_id, name[:200], location, size, permission[:500])).fetchone()
    if not new:
        return None
    db.log(c, actor, f"Added footage: {name}", campaign_id)
    start(c, new["id"])
    return new["id"]


def start(c, fid):
    """(Re)starts the work on a video. Finished parts are kept."""
    c.execute("UPDATE footage SET state='checking', error=NULL WHERE id=%s", (fid,))
    jobs.enqueue(c, "check_footage", {"footage_id": fid}, dedupe=f"check:{fid}", lane="media")


def on_failed(job, error):
    """Shows a final failure on the video's own page as well as on the Health page."""
    if fid := job["payload"].get("footage_id"):
        with db.tx() as c:
            c.execute("UPDATE footage SET state='failed', error=%s WHERE id=%s", (error[:500], fid))
    if kid := job["payload"].get("clip_id"):
        with db.tx() as c:
            c.execute("UPDATE clips SET state='failed', error=%s WHERE id=%s", (error[:500], kid))
    if did := job["payload"].get("download_id"):
        with db.tx() as c:
            c.execute("UPDATE downloads SET state='failed', error=%s WHERE id=%s", (error[:500], did))


def check(footage_id):
    with db.tx() as c:
        f = get(c, footage_id)
    if not f:
        return
    p = source(f)
    seconds, video, audio = ff.probe(p)
    if not video:
        raise jobs.GiveUp("This file has no picture, only sound. Add the video version.")
    if not audio:
        raise jobs.GiveUp("This video has no sound, so there is no speech to read.")
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while chunk := fh.read(8 << 20):
            h.update(chunk)
    with db.tx() as c:
        c.execute("UPDATE footage SET duration=%s, sha256=%s, state='listening' WHERE id=%s", (seconds, h.hexdigest(), footage_id))
        # the same video was already transcribed for another campaign you gave it to: reuse the text, not the permission
        twin = c.execute("SELECT * FROM footage WHERE sha256=%s AND id<>%s AND heard_to>=duration-0.01 LIMIT 1", (h.hexdigest(), footage_id)).fetchone()
        if twin and f["heard_to"] == 0:
            c.execute("INSERT INTO segments SELECT %s,start_s,end_s,words FROM segments WHERE footage_id=%s", (footage_id, twin["id"]))
            c.execute("UPDATE footage SET heard_to=duration, language=%s WHERE id=%s", (twin["language"], footage_id))
        jobs.enqueue(c, "transcribe", {"footage_id": footage_id}, dedupe=f"transcribe:{footage_id}", lane="media")


def preview_path(mid) -> Path:
    return config.DATA_DIR / "previews" / f"{int(mid)}.mp4"


def make_preview(moment_id):
    with db.tx() as c:
        m = c.execute("SELECT m.*, f.location, f.size FROM moments m JOIN footage f ON f.id=m.footage_id WHERE m.id=%s", (moment_id,)).fetchone()
    if not m:
        return
    dst = preview_path(moment_id)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ff.preview(source(m), dst, m["start_s"], m["end_s"])
    with db.tx() as c:
        c.execute("UPDATE moments SET preview=true WHERE id=%s", (moment_id,))


def remove(fid):
    """Deletes a video, its text and its moments. A file in the person's own folder is never touched."""
    with db.tx() as c:
        f = get(c, fid)
        if not f:
            return None
        if c.execute("SELECT 1 FROM posts p JOIN clips k ON k.id=p.clip_id JOIN moments m ON m.id=k.moment_id WHERE m.footage_id=%s AND p.state IN ('sending','posted','submitted')", (fid,)).fetchone():
            return False  # its posts are part of your record
        c.execute("DELETE FROM posts WHERE clip_id IN (SELECT k.id FROM clips k JOIN moments m ON m.id=k.moment_id WHERE m.footage_id=%s)", (fid,))
        ids = [r["id"] for r in c.execute("SELECT id FROM moments WHERE footage_id=%s", (fid,))]
        made = [r["id"] for r in c.execute("SELECT id FROM clips WHERE moment_id=ANY(%s)", (ids,))]
        c.execute("DELETE FROM footage WHERE id=%s", (fid,))
        db.log(c, "You", f"Removed footage: {f['name']}", f["campaign_id"])
    for i in ids:
        preview_path(i).unlink(missing_ok=True)
    for i in made:
        (config.DATA_DIR / "clips" / f"{i}.mp4").unlink(missing_ok=True)
    if f["location"].startswith("upload:"):
        path_of(f).unlink(missing_ok=True)
    return f["campaign_id"]
