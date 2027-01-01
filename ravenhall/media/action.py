"""Finds moments in videos with little speech, from jumps in loudness and movement in the picture."""
import re
import tempfile
import wave
from pathlib import Path

import numpy as np

from . import ff

STEP, PART = 0.5, 20 * 60


def loudness(src, seconds):
    """Loudness in decibels for every half second."""
    out, at = [], 0.0
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        while at < seconds - 0.05:
            ff.speech_wav(src, wav, at, min(PART, seconds - at), 30)
            with wave.open(str(wav)) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
            n = int(16000 * STEP)
            x = x[:len(x) // n * n].reshape(-1, n)
            out.append(20 * np.log10(np.sqrt((x ** 2).mean(1)) + 1e-5))
            at += PART
    return np.concatenate(out) if out else np.zeros(0)


def movement(src):
    """(times, change) between the video's key pictures. Reading only those keeps large videos quick."""
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "v.raw"
        log = ff.run(["ffmpeg", "-hide_banner", "-nostats", "-y", *ff.LOCAL, "-skip_frame", "nokey", "-i", str(src), "-an", "-vf", "scale=32:18,format=gray,showinfo",
                      "-fps_mode", "passthrough", "-f", "rawvideo", str(raw)], 30, want="stderr")
        t = np.array([float(x) for x in re.findall(r"pts_time:\s*([\d.]+)", log)])
        v = np.frombuffer(raw.read_bytes(), np.uint8).astype(np.float32)
    v = v[:len(v) // 576 * 576].reshape(-1, 576)
    n = min(len(t), len(v))
    return (t[1:n], np.abs(np.diff(v[:n], axis=0)).mean(1)) if n > 1 else (np.zeros(0), np.zeros(0))


def pick(seconds, db, moves, lo, hi, want, sents=()):
    """Moments around the loudest jumps, with the build-up before them. Scores compare parts of this video with each other."""
    if len(db) < 8:
        return []
    smooth = np.convolve(np.pad(db, (1, 2), mode="edge"), np.ones(4) / 4, "valid")
    jump = smooth - np.median(smooth)
    length = min(max(18, lo), hi)
    t, change = moves
    usual = np.sort(change)
    peaks = []
    for i in np.argsort(-jump):
        if jump[i] < 1.5 or len(peaks) >= want * 2:
            break
        if all(abs(i - j) * STEP >= length * 0.6 for j in peaks):
            peaks.append(int(i))
    out = []
    for i in peaks:
        peak = i * STEP
        start = max(0.0, min(peak - length * 0.6, seconds - length))
        end = min(seconds, start + length)
        for s in sents:  # don't cut a sentence in half when there is room for it
            if s["start"] < end < s["end"] and s["end"] - start <= hi:
                end = s["end"]
            if s["start"] < start < s["end"] and end - s["start"] <= hi:
                start = s["start"]
        if end - start < lo - 0.01:
            continue
        loud = min(20, round(4 * float(jump[i])))
        seen = change[(t >= start) & (t <= end)]
        move = round(15 * float(np.searchsorted(usual, seen.mean()) / len(usual))) if len(seen) else 0
        text = " ".join(s["text"] for s in sents if s["end"] > start and s["start"] < end)
        first = next((s["text"] for s in sents if start - 0.1 <= s["start"] < end), "")
        out.append(dict(start=start, end=end, score=50 + loud + move, text=text or "(No clear speech)",
                        title=first[:80] or f"Loud moment at {int(peak) // 60}:{int(peak) % 60:02}",
                        reasons=[dict(points=loud, text=f"The sound jumps at {int(peak) // 60}:{int(peak) % 60:02}"), dict(points=move, text="Movement in the picture")]))
    return out


def sparse(sents, seconds):
    return sum(s["end"] - s["start"] for s in sents) < 0.35 * seconds


def find(src, seconds, lo, hi, want, sents):
    return pick(seconds, loudness(src, seconds), movement(src), lo, hi, want, sents)
