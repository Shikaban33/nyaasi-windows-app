"""The app's glue onto the release-picker package (project-packages/release-picker):
quality chips, safety warnings and the "Best" order of search results.

The same rules as the Android app's ReleaseChecks.kt. Episode order in a batch
stays in streaming/episodes.py. No decode check here: VLC decodes in software
whatever the GPU can't. Pure string work: no network, no Qt.
"""

from __future__ import annotations

import dataclasses
import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass

from release_picker import (
    MAX_NAME_CHARS,
    DolbyVision,
    PickPrefs,
    ReleaseCandidate,
    ReleaseInfo,
    Resolution,
    SizeVerdict,
    info_hash_of,
    rank_releases,
    size_verdict,
    suspicious_name,
)
from release_picker import parse as parse_name

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.titles import guess_title

# ── Anime names ──────────────────────────────────────────────────────────────

_NOT_GLUED_LEFT = r"(?<![^\W_])"
_NOT_GLUED_RIGHT = r"(?![^\W_])"
_EP = r"(\d{1,4})(?:v\d{1,2})?"

# "Show - 05", "Show - 05v2", "Show - 01 ~ 12", "Show - 01-12" (a range is a batch)
_DASH_EPISODE = re.compile(rf"\s-\s+{_EP}(?:\s*[-~]\s*{_EP})?{_NOT_GLUED_RIGHT}")
# "Show S2 - 05": season 2's episode 5. The package reads "S2 - 05" as the
# season range 2-5, a scene form that anime names don't use with spaces.
_SEASON_DASH_EPISODE = re.compile(
    rf"{_NOT_GLUED_LEFT}[sS](\d{{1,2}})\s+-\s+{_EP}(?:\s*[-~]\s*{_EP})?{_NOT_GLUED_RIGHT}"
)
# "[05]", "[05v2]". Three digits at most: "[2024]" is a year
_BRACKET_EPISODE = re.compile(r"\[(\d{1,3})(?:v\d{1,2})?\]")
# "[01-12]", "(01 ~ 24)": a batch
_BRACKET_RANGE = re.compile(r"[\[(](\d{1,3})\s*[-~]\s*(\d{1,3})[\])]")
# Words that make a release a batch whatever numbers it names
_BATCH = re.compile(rf"{_NOT_GLUED_LEFT}(?:batch|complete){_NOT_GLUED_RIGHT}", re.I)
_MAX_RANGE = 2000  # longest episode range taken as a batch ("01-12")


def _span(first: int, last: int | None) -> tuple[int, ...]:
    if last is not None and first < last <= first + _MAX_RANGE:
        return tuple(range(first, last + 1))
    return (first,)


def _int(text: str | None) -> int | None:
    return int(text) if text else None


def _anime_episodes(text: str, year: int | None) -> tuple[int, ...]:
    if m := _DASH_EPISODE.search(text):
        first = int(m.group(1))
        if not (len(m.group(1)) == 4 and first == year):  # "Movie - 2019"
            return _span(first, _int(m.group(2)))
    if m := _BRACKET_RANGE.search(text):
        return _span(int(m.group(1)), int(m.group(2)))
    if m := _BRACKET_EPISODE.search(text):
        return (int(m.group(1)),)
    return ()


# A search's names are read many times (chips, safety_check, the "Best" sort,
# episode order): the answers are immutable, so they are cached
_PARSE_CACHE_SIZE = 2048


@functools.lru_cache(maxsize=_PARSE_CACHE_SIZE)
def parse_release(name: str) -> ReleaseInfo:
    """The package's parser plus anime naming: "Show - 05", "Show S2 - 05",
    "[05]", underscores for spaces, "01 ~ 12" ranges and "Batch". The
    package's answer stands where it names episodes ("S01E05", "E05").
    Cached (ReleaseInfo is frozen)."""
    base = parse_name(name)
    text = name[:MAX_NAME_CHARS].replace("_", " ")
    batch = bool(_BATCH.search(text))
    if not base.episodes and (m := _SEASON_DASH_EPISODE.search(text)):
        season = int(m.group(1))
        episodes = _span(int(m.group(2)), _int(m.group(3)))
        return dataclasses.replace(
            base,
            season=season,
            seasons=(season,),
            episodes=episodes,
            is_pack=batch or len(episodes) > 1,
        )
    episodes = () if base.episodes else _anime_episodes(text, base.year)
    if episodes:
        return dataclasses.replace(
            base, episodes=episodes, is_pack=batch or len(episodes) > 1
        )
    if batch and not base.is_pack:
        return dataclasses.replace(base, is_pack=True)
    return base


# ── Quality chips ────────────────────────────────────────────────────────────


def quality_chips(info: ReleaseInfo) -> list[str]:
    """The card's quality chips, only those the name names: "1080p", "HEVC",
    "10-bit", "HDR", "FLAC"."""
    chips = []
    if info.resolution is not Resolution.UNKNOWN:
        chips.append(info.resolution.label)
    if info.codec:
        chips.append({"x265": "HEVC", "x264": "AVC"}.get(info.codec, info.codec))
    if info.ten_bit:
        chips.append("10-bit")
    if info.dolby_vision is not DolbyVision.NONE:
        chips.append("Dolby Vision")
    if info.hdr10:
        chips.append("HDR10+" if info.hdr == "HDR10+" else "HDR")
    if info.audio:
        chips.append(info.audio)
    return chips


# ── Safety ───────────────────────────────────────────────────────────────────

ANIME_EPISODE_MINUTES = 24  # an episode's runtime, for the size check
_MIB = 1024 * 1024
_NYAA_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]i?B|B|Bytes?)\s*$", re.I)
_POWERS = {"K": 1, "M": 2, "G": 3, "T": 4}


def parse_nyaa_size(text: str) -> int:
    """Nyaa's size text ("1.4 GiB", "350.2 MiB", "512 Bytes") in bytes; 0
    when it can't be read."""
    m = _NYAA_SIZE.match(text or "")
    if not m:
        return 0
    return round(float(m.group(1)) * 1024 ** _POWERS.get(m.group(2)[0].upper(), 0))


def episodes_in_release(info: ReleaseInfo) -> int | None:
    """How many episodes the release holds: 1 for one episode, the count of a
    named range ("01-12"), else None (a season pack, a one-number "Batch", a
    movie): unknown."""
    if not info.episodes or (len(info.episodes) == 1 and info.is_pack):
        return None
    return len(info.episodes)


@dataclass(frozen=True)
class SafetyCheck:
    suspicious_name: bool  # password, codec, .exe, keygen, crack... in the name
    size: SizeVerdict
    bytes_per_episode: int = 0  # 0 when unknown
    resolution: Resolution = Resolution.UNKNOWN

    @property
    def flagged(self) -> bool:
        """Watch and Download ask first."""
        return self.suspicious_name or self.size in (
            SizeVerdict.FAKE,
            SizeVerdict.TOO_SMALL,
        )


def _excused_title(name: str) -> str | None:
    """The show's title guessed from a release name, to take out of it before
    the red-flag word check (None when no title can be told apart)."""
    title = guess_title(name)
    return title if title and title != name else None


@functools.lru_cache(maxsize=_PARSE_CACHE_SIZE)
def safety_check(name: str, size_text: str) -> SafetyCheck:
    """A result's name and size (as Nyaa gives it) against an anime episode's
    runtime. The size is judged only for one episode or a counted range. The
    show's title is taken out of the name first, so a show called "Crack"
    isn't flagged. Cached: a card, the "Best" sort and the Watch/Download
    confirmation all ask about the same results."""
    info = parse_release(name)
    title = _excused_title(name)
    titles = [title] if title else []
    size = parse_nyaa_size(size_text)
    count = episodes_in_release(info)
    verdict = size_verdict(
        size_bytes=size,
        r=info.resolution,
        runtime_min=ANIME_EPISODE_MINUTES,
        is_movie=False,
        episodes_in_pack=count,
    )
    per_episode = size // max(1, count) if size > 0 and count is not None else 0
    return SafetyCheck(
        suspicious_name(name, titles), verdict, per_episode, info.resolution
    )


def safety_badges(check: SafetyCheck) -> list[tuple[str, bool]]:
    """Warning badges for the card: (text, danger). Danger is red, else amber."""
    badges = []
    if check.suspicious_name:
        badges.append(("Suspicious name", True))
    if check.size is SizeVerdict.FAKE:
        badges.append(("Likely fake: too small", True))
    elif check.size is SizeVerdict.TOO_SMALL:
        badges.append(("Unusually small", False))
    return badges


def safety_reasons(check: SafetyCheck) -> list[str]:
    """Why a result is flagged, one sentence each (the confirmation dialog).
    Empty when it isn't."""
    reasons = []
    if check.suspicious_name:
        reasons.append(
            "Its name has words that fake uploads and malware use (a password, "
            "a codec, an .exe, a keygen or a crack)."
        )
    mb = round(check.bytes_per_episode / _MIB)
    kind = (
        "an"
        if check.resolution is Resolution.UNKNOWN
        else f"a {check.resolution.label}"
    )
    what = f"{kind} episode (about {ANIME_EPISODE_MINUTES} min)"
    if check.size is SizeVerdict.FAKE:
        reasons.append(
            f"About {mb} MB per episode is far too small for {what}: "
            "it is likely a fake or not a video."
        )
    elif check.size is SizeVerdict.TOO_SMALL:
        reasons.append(
            f"About {mb} MB per episode is small for {what}: the picture may be "
            "poor, or it isn't what its name says."
        )
    return reasons


# ── "Best" order ─────────────────────────────────────────────────────────────


def best_order(results: Sequence[SearchResult]) -> list[SearchResult]:
    """Search results best first (the "Best" sort), by release-picker's
    rank_releases: 1080p first (then 720p, then higher, then lower), then
    healthier swarms (more seeders). Releases the cards warn about (a
    suspicious name, a too-small size) go after the rest. Nothing is left
    out: results the package would drop (0 seeders while others have some)
    follow, ranked the same way among themselves."""
    candidates = [
        ReleaseCandidate(
            item=r,
            name=r.name,
            key=info_hash_of(r.magnet) or r.url or r.name,
            magnet=r.magnet,
            size_bytes=parse_nyaa_size(r.size),
            seeders=max(0, r.seeders),
            leechers=max(0, r.leechers),
            trusted=r.trusted,
        )
        for r in results
    ]
    titles = {t for r in results if (t := _excused_title(r.name))}
    prefs = PickPrefs(
        preferred=Resolution.FHD,
        hide_cam=False,  # a sort hides nothing
        show_all=True,
        runtime_min=ANIME_EPISODE_MINUTES,
        titles=sorted(titles),
    )
    ranked = rank_releases(candidates, prefs, parser=parse_release)
    picked = {id(c) for c in ranked}
    left = [c for c in candidates if id(c) not in picked]
    if left:  # all at 0 seeders: rank_releases keeps them all this time
        ranked += rank_releases(left, prefs, parser=parse_release)
    order = [c.item for c in ranked]
    # The same flag as the card's warning badges, so a warned card never
    # ranks above a clean one (stable: the package's order stays within)
    flagged = {id(r): safety_check(r.name, r.size).flagged for r in results}
    return sorted(order, key=lambda r: flagged[id(r)])
