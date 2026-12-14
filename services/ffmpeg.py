"""Thin, safe ffmpeg wrapper. All functions are synchronous: call via a thread."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import config

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_AUDIO_RE = re.compile(r"Audio:\s*([^\n]+)")


class FFmpegError(RuntimeError):
    pass


def _run(args: list[str], timeout: int | None = None) -> subprocess.CompletedProcess:
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout or config.FFMPEG_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("ffmpeg timeout") from exc
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip()[-400:]
        raise FFmpegError(tail or "ffmpeg failed")
    return proc


def probe(path: Path) -> dict:
    """Return duration, has_audio and channels by reading ffmpeg's banner."""
    proc = subprocess.run(
        [config.FFMPEG, "-hide_banner", "-i", str(path)],
        capture_output=True,
        timeout=30,
    )
    text = proc.stderr.decode("utf-8", "replace")
    duration = 0.0
    match = _DURATION_RE.search(text)
    if match:
        h, m, s = match.groups()
        duration = int(h) * 3600 + int(m) * 60 + float(s)
    audio_line = _AUDIO_RE.search(text)
    channels = 0
    if audio_line:
        ch = re.search(r"(\d+)\s+channels", audio_line.group(1))
        if ch:
            channels = int(ch.group(1))
        elif "mono" in audio_line.group(1):
            channels = 1
        elif "stereo" in audio_line.group(1):
            channels = 2
    return {"duration": duration, "has_audio": bool(audio_line), "channels": channels}


def extract_audio(src: Path, dst: Path, mono: bool = True, bitrate: str = "96k") -> Path:
    args = ["-i", str(src), "-vn", "-map", "0:a:0"]
    if mono:
        args += ["-ac", "1", "-ar", "16000"]
    args += ["-c:a", "libmp3lame", "-b:a", bitrate, str(dst)]
    _run(args)
    return dst


def convert_audio(src: Path, dst: Path, fmt: str) -> Path:
    fmt = fmt.lower()
    base = ["-i", str(src), "-vn", "-map", "0:a:0"]
    if fmt == "mp3":
        codec = ["-c:a", "libmp3lame", "-q:a", "2"]
    elif fmt == "wav":
        codec = ["-c:a", "pcm_s16le"]
    elif fmt == "flac":
        codec = ["-c:a", "flac"]
    elif fmt == "ogg":
        codec = ["-c:a", "libvorbis", "-q:a", "5"]
    elif fmt == "m4a":
        codec = ["-c:a", "aac", "-b:a", "192k"]
    else:
        raise FFmpegError("unsupported format")
    _run(base + codec + [str(dst)])
    return dst


def vocal_remove(src: Path, dst: Path) -> Path:
    info = probe(src)
    if not info["has_audio"]:
        raise FFmpegError("no audio")
    if info["channels"] < 2:
        raise FFmpegError("stereo required")
    _run(
        [
            "-i",
            str(src),
            "-vn",
            "-map",
            "0:a:0",
            "-af",
            "pan=stereo|c0=c0-c1|c1=c1-c0",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(dst),
        ]
    )
    return dst


def clean_audio(src: Path, dst: Path) -> Path:
    info = probe(src)
    if not info["has_audio"]:
        raise FFmpegError("no audio")
    _run(
        [
            "-i",
            str(src),
            "-vn",
            "-map",
            "0:a:0",
            "-af",
            "highpass=f=80,lowpass=f=12000,afftdn=nf=-25",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(dst),
        ]
    )
    return dst


def _atempo_chain(speed: float) -> str:
    speed = max(0.5, min(4.0, float(speed)))
    parts: list[str] = []
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append(f"atempo={speed:.4f}")
    return ",".join(parts)


def edit_audio(
    src: Path,
    dst: Path,
    speed: float | None = None,
    volume_db: float | None = None,
    start: float | None = None,
    end: float | None = None,
) -> Path:
    info = probe(src)
    if not info["has_audio"]:
        raise FFmpegError("no audio")
    args: list[str] = []
    if start is not None and start > 0:
        args += ["-ss", f"{start:.3f}"]
    if end is not None and end > (start or 0):
        args += ["-t", f"{end - (start or 0):.3f}"]
    args += ["-i", str(src), "-vn", "-map", "0:a:0"]
    filters: list[str] = []
    if speed and abs(speed - 1.0) > 0.001:
        filters.append(_atempo_chain(speed))
    if volume_db:
        filters.append(f"volume={volume_db:+.1f}dB")
    if filters:
        args += ["-af", ",".join(filters)]
    args += ["-c:a", "libmp3lame", "-q:a", "2", str(dst)]
    _run(args)
    return dst
