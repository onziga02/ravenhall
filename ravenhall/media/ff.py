"""Runs FFmpeg safely: local files only, with a time limit."""
import json
import os
import subprocess

from ..core.jobs import GiveUp

LOCAL = ["-protocol_whitelist", "file,pipe"]


def run(args, minutes, want="stdout"):
    p = subprocess.run(args, capture_output=True, text=True, timeout=minutes * 60, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise RuntimeError(f"{args[0]} failed: {p.stderr.strip()[-300:]}")
    return getattr(p, want)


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


def info(path):
    """Size, length and sound of a finished clip."""
    d = json.loads(run(["ffprobe", "-v", "error", *LOCAL, "-show_entries", "format=duration:stream=codec_type,width,height", "-of", "json", str(path)], 2))
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    return dict(seconds=float(d["format"]["duration"]), width=v["width"], height=v["height"], audio=any(s["codec_type"] == "audio" for s in d["streams"]))


def vertical(src, dst, start, end, ass, layout):
    """A finished 1080 by 1920 clip. "fit" keeps the whole picture over a blurred copy; "fill" crops the sides."""
    if layout == "fill":
        v = "[0:v:0]fps=30,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[p]"
    else:
        v = ("[0:v:0]fps=30,split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=12,eq=brightness=-0.12,scale=1080:1920,setsar=1[bg];"
             "[b]scale=1080:1920:force_original_aspect_ratio=decrease,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[p]")
    tmp = dst.with_suffix(".part.mp4")
    length = f"{end - start:.3f}"
    run(["ffmpeg", "-v", "error", "-y", *LOCAL, "-ss", f"{start:.3f}", "-t", length, "-i", str(src), "-filter_complex",
         f"{v};[p]ass='{ass}',format=yuv420p[v];[0:a:0]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a1]", "-map", "[v]", "-map", "[a1]", "-t", length,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", str(max(1, (os.cpu_count() or 2) // 2)),
         "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-map_metadata", "-1", "-movflags", "+faststart", str(tmp)], 30)
    tmp.replace(dst)
