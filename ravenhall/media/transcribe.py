"""The transcriber: speech to text with the time of every word. Runs on this computer and continues where it stopped."""
import os
import tempfile
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np
from psycopg.types.json import Jsonb

from ..core import config, db, jobs
from . import ff, vault


PART = 20 * 60  # seconds heard at a time, which keeps memory use small for long videos


@lru_cache(maxsize=1)
def model():
    from faster_whisper import WhisperModel
    # half the processor, so the computer stays usable
    return WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=max(1, (os.cpu_count() or 2) // 2),
                        download_root=str(config.DATA_DIR / "models"))


def listen(wav, language=None):
    """Yields (language, start, end, [[word, start, end], …])."""
    with wave.open(str(wav)) as w:
        sound = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    if not len(sound):
        return
    parts, info = model().transcribe(sound, language=language, word_timestamps=True, vad_filter=True, beam_size=5, condition_on_previous_text=False)
    for s in parts:
        yield info.language, s.start, s.end, [[w.word.strip(), round(w.start, 2), round(w.end, 2)] for w in s.words or [] if w.word.strip()]


def transcribe(footage_id):
    with db.tx() as c:
        f = vault.get(c, footage_id)
    if not f:
        return
    done, total, language = f["heard_to"], f["duration"], f["language"]
    while done < total - 0.01:
        part_end = min(done + PART, total)
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "speech.wav"
            ff.speech_wav(vault.source(f), wav, done, part_end - done, 30)
            start, resume = done, part_end
            for lang, _, _, words in listen(wav, language):
                language = language or lang
                words = [[w, round(a + start, 2), round(b + start, 2)] for w, a, b in words]
                if words and part_end < total and words[-1][2] > part_end - 1.5 and words[0][1] > start + 1:
                    resume = words[0][1] - 0.1  # this line may be cut off, so hear it whole in the next part
                    break
                if words and not save(footage_id, words, language):
                    return  # removed while we were listening
                jobs.stop_if_paused()
        done = resume
        with db.tx() as c:
            c.execute("UPDATE footage SET heard_to=%s WHERE id=%s", (done, footage_id))
    with db.tx() as c:
        c.execute("UPDATE footage SET heard_to=duration WHERE id=%s", (footage_id,))
        if not c.execute("SELECT 1 FROM segments WHERE footage_id=%s LIMIT 1", (footage_id,)).fetchone():
            raise jobs.GiveUp("No speech was found in this video.")
        queue_find(c, footage_id)


def save(fid, words, language):
    with db.tx() as c:
        if not c.execute("UPDATE footage SET heard_to=%s, language=coalesce(language,%s) WHERE id=%s RETURNING 1", (words[-1][2], language, fid)).fetchone():
            return False
        c.execute("INSERT INTO segments VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING", (fid, words[0][1], words[-1][2], Jsonb(words)))
        return True


def queue_find(c, fid):
    """Looks for moments. Only an open question about length holds this up; the others matter later, for the finished clip."""
    from ..pipeline import current_rules
    f = vault.get(c, fid)
    if any(r["blocking"] and r["key"] == "length" for r in current_rules(c, f["campaign_id"])):
        c.execute("UPDATE footage SET state='blocked' WHERE id=%s", (fid,))
        return
    c.execute("UPDATE footage SET state='finding', error=NULL WHERE id=%s", (fid,))
    jobs.enqueue(c, "find_moments", {"footage_id": fid}, dedupe=f"find:{fid}", lane="media")


def answers_changed(c, cid):
    """Called when a campaign's questions are answered: starts any video that was waiting for it."""
    for r in c.execute("SELECT id FROM footage WHERE campaign_id=%s AND state='blocked'", (cid,)).fetchall():
        queue_find(c, r["id"])
