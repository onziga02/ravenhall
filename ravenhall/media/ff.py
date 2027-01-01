"""Runs FFmpeg safely: local files only, with a time limit."""
import json
import subprocess

from ..core.jobs import GiveUp

LOCAL = ["-protocol_whitelist", "file,pipe"]


def run(args, minutes):
    p = subprocess.run(args, capture_output=True, text=True, timeout=minutes * 60, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise RuntimeError(f"{args[0]} failed: {p.stderr.strip()[-300:]}")
    return p.stdout


def probe(path):
    """(seconds, has_video, has_audio). Raises GiveUp when the file isn't playable."""
    try:
        d = json.loads(run(["ffprobe", "-v", "error", *LOCAL, "-show_entries", "format=duration:stream=codec_type:stream_disposition=attached_pic",
                            "-of", "json", str(path)], 2))
        kinds = [s["codec_type"] for s in d.get("streams", []) if not s.get("disposition", {}).get("attached_pic")]
        return float(d["format"]["duration"]), "video" in kinds, "audio" in kinds
    except (RuntimeError, KeyError, ValueError) as e:
        raise GiveUp("This file can't be played. Check that it is a finished video file.") from e


def speech_wav(src, dst, start, seconds, minutes):
    """Mono 16 kHz audio of one part of the video, which is what the transcriber needs."""
    run(["ffmpeg", "-v", "error", "-y", *LOCAL, "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)], minutes)


def preview(src, dst, start, end):
    """A small, quick copy of one moment for the review page."""
    tmp = dst.with_suffix(".part.mp4")
    run(["ffmpeg", "-v", "error", "-y", *LOCAL, "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", "0:a:0",
         "-vf", "scale=-2:'min(480,ih)',format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-c:a", "aac", "-b:a", "96k", "-ac", "2",
         "-movflags", "+faststart", str(tmp)], 15)
    tmp.replace(dst)
