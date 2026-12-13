"""Small formatting and parsing helpers for the UI."""

from __future__ import annotations

import html
import re
from email.utils import parsedate_to_datetime
from typing import Any

_SIZE_RE = re.compile(r"([\d.]+)\s*(\w+)")
_MIB_PER_UNIT: dict[str, float] = {
    "b": 1 / 1024**2,
    "kb": 1 / 1024,
    "kib": 1 / 1024,
    "mb": 1,
    "mib": 1,
    "gb": 1024,
    "gib": 1024,
    "tb": 1024**2,
    "tib": 1024**2,
}


def parse_size_mib(size: str) -> float:
    """Convert a size such as '1.4 GiB' to MiB; unparseable input gives 0."""
    match = _SIZE_RE.match(str(size or "").replace("\xa0", " ").strip())
    if not match:
        return 0.0
    try:
        value = float(match.group(1))
    except ValueError:
        return 0.0
    return value * _MIB_PER_UNIT.get(match.group(2).lower(), 1.0)


def safe_int(value: Any) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def truncate(text: str, limit: int) -> str:
    return text[:limit] + "..." if len(text) > limit else text


def format_eta(seconds: float) -> str:
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s"


def format_time(ms: int) -> str:
    """Milliseconds as a player-style time: '4:05' or '1:02:03'."""
    seconds = max(0, ms) // 1000
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


_BRACKETED_RE = re.compile(r"\[[^\]]*\]")
_TECH_PARENS_RE = re.compile(
    r"\([^)]*\b(\d{3,4}p|x26[45]|h\.?26[45]|hevc|avc|aac|flac|bd|web(-?dl|rip)?"
    r"|10.?bit)\b[^)]*\)",
    re.IGNORECASE,
)


def episode_label(file_name: str) -> str:
    """A short episode name for lists: "[Erai-raws] Show - 03 [1080p][ABCD].mkv"
    becomes "Show - 03". Falls back to the file name without its extension."""
    stem = re.split(r"[\\/]", file_name)[-1].rsplit(".", 1)[0]
    text = _TECH_PARENS_RE.sub(" ", _BRACKETED_RE.sub(" ", stem))
    if " " not in text.strip():
        text = text.replace("_", " ").replace(".", " ")
    return " ".join(text.split()).strip(" -_.") or stem


def plain_tooltip(text: str) -> str:
    """A tooltip that shows `text` as is. Qt guesses whether a tooltip is HTML,
    and torrent names come from anonymous uploaders: a name with an <img> tag
    could make Qt fetch a remote (on Windows, network-share) image. Escaped
    inside <qt> it is always shown literally."""
    if not text:
        return ""
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def short_date(rss_date: str) -> str:
    """Nyaa's "Sat, 13 Dec 2025 10:00:00 -0000" as "2025-12-13" ("" if empty)."""
    if not rss_date:
        return ""
    try:
        return parsedate_to_datetime(rss_date).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return rss_date
