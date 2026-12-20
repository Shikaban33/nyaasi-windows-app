"""Anime details (cover, synopsis, score...) from AniList's public API.

https://docs.anilist.co - free, no account or API key needed. Only the show's
title is sent.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import html
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ANILIST_URL = "https://graphql.anilist.co"
MAL_ANIME_URL = "https://myanimelist.net/anime/{id}"
TIMEOUT = 15  # seconds
# Cover images are cached on disk so the home page loads instantly next time
IMAGE_CACHE_DIR = Path(tempfile.gettempdir()) / "NyaaTorrent" / "covers"
USER_AGENT = "NyaaTorrent"
# AniList allows roughly 30-90 requests a minute; past that it answers 429
RATE_LIMIT_RETRIES = 2
MAX_RETRY_WAIT = 10  # seconds; longer waits are reported instead
# After AniList gave up on us (429), every request fails fast for this long
# instead of asking again: a search shows up to 50 cards, and each asking
# AniList anyway only keeps it refusing
RATE_LIMIT_COOLDOWN = 30  # seconds (longer if AniList's Retry-After says so)
MAX_RATE_LIMIT_COOLDOWN = 300  # seconds
# A failed lookup or download (network down, AniList busy) is answered from
# memory for this long, so the other cards of the same show don't all retry it
ERROR_TTL = 30  # seconds


class RateLimitedError(OSError):
    """AniList is refusing requests for a moment (too many of them)."""

    def __str__(self) -> str:
        return "AniList is busy right now (too many requests). Try again in a minute."


_QUERY = """
query ($search: String) {
  Media(search: $search, type: ANIME) {
    siteUrl
    idMal
    title { romaji english native }
    coverImage { extraLarge large color }
    description(asHtml: false)
    format
    episodes
    duration
    status
    season
    seasonYear
    averageScore
    genres
    studios(isMain: true) { nodes { name } }
    nextAiringEpisode { episode timeUntilAiring }
  }
}
"""


@dataclass(frozen=True)
class AnimeInfo:
    title: str  # romaji
    english: str = ""
    native: str = ""
    url: str = ""
    cover_url: str = ""
    thumb_url: str = ""  # a small version of the cover, for thumbnails
    color: str = ""  # cover's dominant color, e.g. "#e4a15d"
    synopsis: str = ""
    format: str = ""  # TV, MOVIE, OVA...
    episodes: int | None = None
    duration: int | None = None  # minutes per episode
    status: str = ""
    season: str = ""  # e.g. "Fall 2023"
    score: int | None = None  # 0-100
    genres: tuple[str, ...] = field(default_factory=tuple)
    studio: str = ""
    next_episode: int | None = None
    next_episode_in: int | None = None  # seconds
    mal_id: int | None = None

    @property
    def mal_url(self) -> str:
        return MAL_ANIME_URL.format(id=self.mal_id) if self.mal_id else ""


# ── Guessing the show from a release name ────────────────────────────────────

_BRACKETS_RE = re.compile(r"\[[^\]]*\]|\{[^}]*\}")
_PARENS_RE = re.compile(r"\([^)]*\)")
_EXTENSION_RE = re.compile(r"\.(mkv|mp4|avi|m4v|webm|ts|mov|wmv|flv)$", re.I)
# Everything from the episode/season/quality marker onwards is not the title
_CUT_RE = re.compile(
    r"(\s[-–]\s*\d{1,4}(v\d)?\b"  # " - 05", " - 12v2"
    r"|\s[-–]\s*S\d+"  # " - S02E01"
    r"|\bS\d{1,2}(E\d{1,3})?\b"  # "S01E05", "S02"
    r"|\b(E|EP|Episode)\s?\d{1,4}\b"
    r"|\b(Season|Saison)\s?\d+"
    r"|\b\d{1,2}(st|nd|rd|th) Season"
    r"|\b(480|540|720|1080|2160)p\b"
    r"|\b(BD|BDRip|BluRay|WEB(-?DL|Rip)?|HEVC|x26[45]|AV1|Batch|Complete|Dual)\b"
    r"|\s\|\s)",
    re.I,
)


def guess_title(release_name: str) -> str:
    """The show's name from a torrent name.

    "[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2].mkv" -> "Sousou no Frieren"
    """
    name = _EXTENSION_RE.sub("", release_name.strip())
    name = _BRACKETS_RE.sub(" ", name)
    name = _PARENS_RE.sub(" ", name)
    name = name.replace("_", " ")
    if name.count(".") >= 2 and " " not in name.strip():
        name = name.replace(".", " ")  # Dotted.Release.Names
    name = re.sub(r"\s+", " ", name)
    match = _CUT_RE.search(name)
    if match and match.start() > 0:
        name = name[: match.start()]
    name = name.strip(" -–_.:")
    return name or release_name


# ── AniList ──────────────────────────────────────────────────────────────────


def _clean_synopsis(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_now = time.monotonic  # the clock of the cooldowns (tests replace it)
_busy_lock = threading.Lock()
_busy_until = 0.0  # _now() until which AniList is not asked


def _rate_limited(wait: float) -> RateLimitedError:
    """Remember that AniList refused us, so nobody asks it again for a while."""
    global _busy_until
    pause = min(max(wait, RATE_LIMIT_COOLDOWN), MAX_RATE_LIMIT_COOLDOWN)
    with _busy_lock:
        _busy_until = max(_busy_until, _now() + pause)
    return RateLimitedError()


def _post(query: str, variables: dict) -> dict:
    with _busy_lock:
        if _now() < _busy_until:
            raise RateLimitedError()  # still cooling down after a 429
    body = json.dumps({"query": query, "variables": variables}).encode()
    request = urllib.request.Request(
        ANILIST_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            wait = _retry_after(exc, default=2 * (attempt + 1))
            if attempt == RATE_LIMIT_RETRIES or wait > MAX_RETRY_WAIT:
                raise _rate_limited(wait) from exc
            time.sleep(wait)  # runs on a worker thread, never the GUI
    raise _rate_limited(RATE_LIMIT_COOLDOWN)


def _retry_after(error: urllib.error.HTTPError, default: int) -> int:
    try:
        return max(1, int(error.headers.get("Retry-After", default)))
    except (TypeError, ValueError):
        return default


# ── Caching: one request per show / per image ────────────────────────────────


class _Flight:
    """One request in progress; the callers that join it wait for `done`."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


class _SingleFlight[T]:
    """Results by key, each computed once even when many threads ask at once.

    lru_cache alone isn't enough: callers asking for the same key at the same
    moment all miss and all send the request. Here the first caller computes
    the result while the others wait for it and share it - "nothing found"
    (None) included. A failure is shared with the callers waiting for it and
    remembered for `error_ttl` seconds; after that the next caller tries again.
    """

    def __init__(self, maxsize: int, error_ttl: float = ERROR_TTL) -> None:
        self._maxsize = maxsize
        self._error_ttl = error_ttl
        self._lock = threading.Lock()
        self._results: OrderedDict[str, T] = OrderedDict()
        self._errors: dict[str, tuple[float, Exception]] = {}
        self._flights: dict[str, _Flight] = {}

    def get(self, key: str, compute: Callable[[], T], retry_errors: bool = False) -> T:
        with self._lock:
            if key in self._results:
                self._results.move_to_end(key)
                return self._results[key]
            failed = self._errors.get(key)
            if failed is not None:
                if retry_errors or _now() >= failed[0]:
                    del self._errors[key]
                else:
                    raise failed[1]
            flight = self._flights.get(key)
            leader = flight is None
            if leader:
                flight = self._flights[key] = _Flight()
        if not leader:
            # The lock is not held here: the leader needs it to finish
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.value  # type: ignore[return-value]
        try:
            value = compute()
        except BaseException as exc:
            flight.error = exc
            with self._lock:
                del self._flights[key]
                if isinstance(exc, Exception):
                    self._errors[key] = (_now() + self._error_ttl, exc)
            flight.done.set()
            raise
        flight.value = value
        with self._lock:
            del self._flights[key]
            self._results[key] = value
            while len(self._results) > self._maxsize:
                self._results.popitem(last=False)
        flight.done.set()
        return value

    def clear(self) -> None:
        with self._lock:
            self._results.clear()
            self._errors.clear()


_info_cache: _SingleFlight[AnimeInfo | None] = _SingleFlight(maxsize=256)
_image_cache: _SingleFlight[bytes] = _SingleFlight(maxsize=256)


def show_key(title: str) -> str:
    """The cache key of a show title: case, punctuation and spacing don't
    matter ("One Piece", "one.piece", "ONE PIECE " are the same show)."""
    return " ".join(re.sub(r"[\W_]+", " ", title.casefold()).split())


def clear_caches() -> None:
    """Forget remembered lookups, images and AniList's rate limit (tests)."""
    global _busy_until
    _info_cache.clear()
    _image_cache.clear()
    with _busy_lock:
        _busy_until = 0.0


def fetch_anime_info(title: str, retry_errors: bool = False) -> AnimeInfo | None:
    """Look `title` up on AniList. None if nothing matches.

    Each show is asked once per run, however many cards (episodes, release
    groups, resolutions...) ask for it at once; their titles are compared by
    show_key(). A recent failure is raised again without asking AniList,
    unless `retry_errors` (the user asked again).

    Raises OSError on network problems.
    """
    title = title.strip()
    key = show_key(title) or title
    return _info_cache.get(key, lambda: _lookup(title), retry_errors)


def _lookup(title: str) -> AnimeInfo | None:
    try:
        data = _post(_QUERY, {"search": title})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # AniList answers "Not Found." when nothing matches
            return None
        raise
    media = (data.get("data") or {}).get("Media")
    if not media:
        return None
    titles = media.get("title") or {}
    cover = media.get("coverImage") or {}
    season = " ".join(
        str(part).title()
        for part in (media.get("season"), media.get("seasonYear"))
        if part
    )
    studios = (media.get("studios") or {}).get("nodes") or []
    airing = media.get("nextAiringEpisode") or {}
    return AnimeInfo(
        title=titles.get("romaji") or titles.get("english") or title,
        english=titles.get("english") or "",
        native=titles.get("native") or "",
        url=media.get("siteUrl") or "",
        cover_url=cover.get("extraLarge") or "",
        thumb_url=cover.get("large") or "",
        color=cover.get("color") or "",
        synopsis=_clean_synopsis(media.get("description")),
        format=(media.get("format") or "").replace("_", " "),
        episodes=media.get("episodes"),
        duration=media.get("duration"),
        status=(media.get("status") or "").replace("_", " ").title(),
        season=season,
        score=media.get("averageScore"),
        genres=tuple(media.get("genres") or ()),
        studio=studios[0]["name"] if studios else "",
        next_episode=airing.get("episode"),
        next_episode_in=airing.get("timeUntilAiring"),
        mal_id=media.get("idMal"),
    )


MAX_IMAGE_BYTES = 10 * 1024 * 1024  # covers are a few hundred KB


def fetch_image(url: str) -> bytes:
    """Image bytes, from the disk cache when possible.

    Downloaded once per run, however many callers ask for it at once.
    """
    return _image_cache.get(url, lambda: _load_image(url))


def _image_path(url: str) -> Path:
    suffix = Path(url.split("?")[0]).suffix[:5] or ".img"
    return IMAGE_CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + suffix)


def _load_image(url: str) -> bytes:
    cached = _image_path(url)
    try:
        data = cached.read_bytes()
        if data:
            return data  # downloaded in an earlier run
    except OSError:
        pass
    if not url.startswith("https://"):
        raise ValueError(f"Not an https image URL: {url}")  # no file:// etc.
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image too big: {url}")
    partial = cached.with_name(f"{cached.name}.{threading.get_ident()}.part")
    try:
        IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(data)
        os.replace(partial, cached)  # never a half-written cover on disk
    except OSError:  # caching is only an optimization
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
    return data


# ── Home page lists ──────────────────────────────────────────────────────────

SEASONS = ("WINTER", "SPRING", "SUMMER", "FALL")  # Jan-Mar, Apr-Jun, ...
HOME_ITEMS_PER_SECTION = 20


@dataclass(frozen=True)
class HomeEntry:
    """One poster on the home page."""

    title: str  # romaji, what most release names use
    english: str = ""
    cover_url: str = ""
    score: int | None = None
    format: str = ""
    episodes: int | None = None
    next_episode: int | None = None
    next_episode_in: int | None = None  # seconds


_SEQUEL_RE = re.compile(
    r"\s*(\b\d+(st|nd|rd|th) Season\b|\bSeason \d+\b|\bPart \d+\b|\b2nd Cour\b)",
    re.I,
)


def search_term(title: str) -> str:
    """What to search nyaa for: release names rarely say "2nd Season"."""
    term = _SEQUEL_RE.sub("", title).strip(" :-")
    return term or title


def season_of(date: datetime.date) -> tuple[str, int]:
    return SEASONS[(date.month - 1) // 3], date.year


def next_season(season: str, year: int) -> tuple[str, int]:
    index = SEASONS.index(season) + 1
    return SEASONS[index % 4], year + index // 4


def home_sections(today: datetime.date) -> list[tuple[str, str, str]]:
    """(key, heading, AniList filter arguments) for each home page row."""
    season, year = season_of(today)
    upcoming, upcoming_year = next_season(season, year)
    return [
        ("trending", "Trending now", "sort: TRENDING_DESC"),
        (
            "season",
            f"{season.title()} {year} season",
            f"season: {season}, seasonYear: {year}, sort: POPULARITY_DESC",
        ),
        ("ongoing", "Ongoing", "status: RELEASING, sort: POPULARITY_DESC"),
        (
            "upcoming",
            f"Coming in {upcoming.title()} {upcoming_year}",
            f"season: {upcoming}, seasonYear: {upcoming_year}, sort: POPULARITY_DESC",
        ),
        ("popular", "All-time popular", "sort: POPULARITY_DESC"),
        ("top", "Top rated", "sort: SCORE_DESC"),
    ]


_HOME_FIELDS = """
      title { romaji english }
      coverImage { large }
      averageScore
      format
      episodes
      nextAiringEpisode { episode timeUntilAiring }
"""


def fetch_home_sections(
    today: datetime.date | None = None,
) -> list[tuple[str, list[HomeEntry]]]:
    """All home page rows in a single AniList request: [(heading, entries)].

    Raises OSError on network problems.
    """
    sections = home_sections(today or datetime.date.today())
    parts = [
        f"{key}: Page(perPage: {HOME_ITEMS_PER_SECTION}) {{\n"
        f"    media(type: ANIME, isAdult: false, {args}) {{{_HOME_FIELDS}    }}\n"
        "  }"
        for key, _heading, args in sections
    ]
    data = _post("query {\n  " + "\n  ".join(parts) + "\n}", {})
    pages = data.get("data") or {}
    result = []
    for key, heading, _args in sections:
        entries = []
        for media in (pages.get(key) or {}).get("media") or []:
            titles = media.get("title") or {}
            airing = media.get("nextAiringEpisode") or {}
            title = titles.get("romaji") or titles.get("english")
            if not title:
                continue
            entries.append(
                HomeEntry(
                    title=title,
                    english=titles.get("english") or "",
                    cover_url=(media.get("coverImage") or {}).get("large") or "",
                    score=media.get("averageScore"),
                    format=(media.get("format") or "").replace("_", " "),
                    episodes=media.get("episodes"),
                    next_episode=airing.get("episode"),
                    next_episode_in=airing.get("timeUntilAiring"),
                )
            )
        if entries:
            result.append((heading, entries))
    return result
