"""Read-only sidecar subtitle tracks for an already-authorized local video.

The caller must authenticate the owner and resolve the requested video in the
private library first. No subtitle downloads, external calls or path lookups
from untrusted client input.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
from contextlib import contextmanager

MAX_TRACKS = 24
MAX_SIZE = 2 * 1024 * 1024
MAX_SCAN = 4096
VIDEO_SUFFIXES = {".mp4", ".webm", ".m4v", ".mkv", ".mov"}
LANGUAGE = re.compile(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,3}")
TRACK_ID = re.compile(r"sub-[a-f0-9]{32}")
LANG_ALIASES = {"eng": "en", "deu": "de", "ger": "de", "fra": "fr", "fre": "fr", "ita": "it",
                "spa": "es", "por": "pt", "nld": "nl", "dut": "nl", "jpn": "ja", "zho": "zh",
                "chi": "zh", "kor": "ko", "rus": "ru"}
LANG_LABELS = {"en": "English", "de": "German", "fr": "French", "it": "Italian", "es": "Spanish",
               "pt": "Portuguese", "nl": "Dutch", "ja": "Japanese", "zh": "Chinese",
               "ko": "Korean", "ru": "Russian", "und": "Unknown language"}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@contextmanager
def _video_parent(root, video_path):
    """Open only directory components within the trusted private library.

    Holding a directory descriptor prevents a symlink or rename race from
    redirecting later reads into an unrelated path.
    """
    root = Path(root).absolute()
    video = Path(video_path).absolute()
    rel = video.relative_to(root)
    if not rel.parts or any(p in (".", "..") or p.startswith(".") for p in rel.parts):
        raise ValueError("Unsafe video path")
    if video.suffix.lower() not in VIDEO_SUFFIXES:
        raise ValueError("Unsupported video")
    fd = os.open(root, DIR_FLAGS)
    try:
        for p in rel.parts[:-1]:
            child = os.open(p, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        if not stat.S_ISREG(os.stat(rel.name, dir_fd=fd, follow_symlinks=False).st_mode):
            raise ValueError("Unsafe video")
        yield fd, rel.stem
    finally:
        os.close(fd)


def _candidate(stem, name):
    p = Path(name)
    if p.suffix.lower() not in (".vtt", ".srt") or name.startswith("."):
        return None
    if p.stem == stem:
        language = "und"
    elif p.stem.startswith(stem + "."):
        tag = p.stem[len(stem) + 1:]
        if not LANGUAGE.fullmatch(tag):
            return None
        bits = tag.lower().split("-")
        bits[0] = LANG_ALIASES.get(bits[0], bits[0])
        language = "-".join(bits)
    else:
        return None
    parent, _, variant = language.partition("-")
    label = LANG_LABELS.get(parent, parent.upper())
    if variant:
        label += " (" + variant.upper() + ")"
    digest = hashlib.sha256(os.fsencode(name)).hexdigest()[:32]
    return {"id": "sub-" + digest, "language": language, "label": label}


def _candidates(fd, stem):
    found = []
    with os.scandir(fd) as directory:
        for scanned, entry in enumerate(directory):
            if scanned >= MAX_SCAN:
                break
            data = _candidate(stem, entry.name)
            if data is None:
                continue
            try:
                info = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_SIZE:
                    continue
            except OSError:
                continue
            found.append((entry.name, data))
    found.sort(key=lambda x: (x[1]["language"], Path(x[0]).suffix.lower() != ".vtt", x[0]))
    return found[:MAX_TRACKS]


def tracks(root, video_path):
    """Return bounded, opaque track identities and presentation metadata."""
    try:
        with _video_parent(root, video_path) as (fd, stem):
            return [data for _, data in _candidates(fd, stem)]
    except (OSError, ValueError, TypeError):
        return []


def _timestamp(value):
    m = re.fullmatch(r"(\d{2,3}):([0-5]\d):([0-5]\d),(\d{3})", value)
    if m is None:
        raise ValueError("Invalid subtitle timestamp")
    return f"{m[1]}:{m[2]}:{m[3]}.{m[4]}"


def _srt(text):
    cues = []
    for block in re.split(r"\n[ \t]*\n+", text.strip()):
        lines = block.split("\n")
        if lines and re.fullmatch(r"\d+", lines[0].strip()):
            lines = lines[1:]
        if len(lines) < 2:
            raise ValueError("Invalid subtitle cue")
        timing = re.fullmatch(r"\s*(\d{2,3}:\d\d:\d\d,\d\d\d)\s+-->\s+(\d{2,3}:\d\d:\d\d,\d\d\d)\s*", lines[0])
        if timing is None:
            raise ValueError("Invalid subtitle cue")
        begin, end = _timestamp(timing[1]), _timestamp(timing[2])
        cues.append(begin + " --> " + end + "\n" + "\n".join(lines[1:]))
    if not cues:
        raise ValueError("Empty subtitles")
    return "WEBVTT\n\n" + "\n\n".join(cues) + "\n"


def vtt(root, video_path, track_id):
    """Read a discovered track (never a caller-supplied filename) as WebVTT."""
    if not isinstance(track_id, str) or not TRACK_ID.fullmatch(track_id):
        return None
    try:
        with _video_parent(root, video_path) as (fd, stem):
            name = next((n for n, data in _candidates(fd, stem) if data["id"] == track_id), None)
            if name is None:
                return None
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
            with os.fdopen(descriptor, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_SIZE:
                    return None
                raw = file.read(MAX_SIZE + 1)
            if not raw or len(raw) > MAX_SIZE:
                return None
        data = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        if "\x00" in data:
            return None
        if Path(name).suffix.lower() == ".srt":
            return _srt(data)
        if not re.match(r"^WEBVTT(?:[ \t][^\n]*)?\n", data):
            return None
        return data
    except (OSError, UnicodeError, ValueError, TypeError):
        return None
