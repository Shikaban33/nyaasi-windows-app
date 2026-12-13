"""Anime details (cover, synopsis, score...) from AniList's public API.

https://docs.anilist.co - free, no account or API key needed. Only the show's
title is sent.
"""

from __future__ import annotations

import datetime
import hashlib
import html
import json
import re
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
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


def _post(query: str, variables: dict) -> dict:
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
                raise RateLimitedError() from exc
            time.sleep(wait)  # runs on a worker thread, never the GUI
    raise RateLimitedError()


def _retry_after(error: urllib.error.HTTPError, default: int) -> int:
    try:
        return max(1, int(error.headers.get("Retry-After", default)))
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=128)
def fetch_anime_info(title: str) -> AnimeInfo | None:
    """Look `title` up on AniList. None if nothing matches.

    Raises OSError on network problems.
    """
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


@lru_cache(maxsize=256)
def fetch_image(url: str) -> bytes:
    """Image bytes, from the disk cache when possible."""
    suffix = Path(url.split("?")[0]).suffix[:5] or ".img"
    cached = IMAGE_CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + suffix)
    try:
        return cached.read_bytes()
    except OSError:
        pass
    if not url.startswith("https://"):
        raise ValueError(f"Not an https image URL: {url}")  # no file:// etc.
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image too big: {url}")
    try:
        IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
    except OSError:
        pass  # caching is only an optimization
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
