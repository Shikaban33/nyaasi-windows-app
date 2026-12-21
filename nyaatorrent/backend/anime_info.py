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
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from nyaatorrent.backend.titles import (
    Candidate,
    best_match,
    guess_title,
    search_term,
    short_search,
    show_key,
    split_title,
)

__all__ = ["guess_title", "search_term", "show_key"]  # re-exported (callers, tests)

ANILIST_URL = "https://graphql.anilist.co"
MAL_ANIME_URL = "https://myanimelist.net/anime/{id}"
TIMEOUT = 15  # seconds
# Cover images are cached on disk so the home page loads instantly next time
IMAGE_CACHE_DIR = Path(tempfile.gettempdir()) / "NyaaTorrent" / "covers"
# So are show details and the Home page rows: a restart doesn't ask AniList
# again (its rate limit is small). One JSON file per show, plus home.json.
INFO_CACHE_DIR = Path(tempfile.gettempdir()) / "NyaaTorrent" / "anilist"
INFO_TTL = 7 * 24 * 3600  # seconds; a found show (until its next episode airs)
NOT_FOUND_TTL = 24 * 3600  # "AniList has no such show" (it may be added)
HOME_TTL = 3600  # the Home page rows (trending changes)
MAX_INFO_FILES = 3000  # beyond this the oldest shows are forgotten...
PRUNE_TO = 2500  # ...down to this many
PRUNE_EVERY = 100  # writes between two checks of the folder's size
_DISK_FORMAT = 1  # bump when the files' content changes: old files are misses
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


SEARCH_CANDIDATES = 8  # AniList hits per search compared with the title

_MEDIA_FIELDS = """
  siteUrl
  idMal
  title { romaji english native }
  synonyms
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
"""


_PAGE = """ {alias}: Page(perPage: $perPage) {{
  media(search: {search}, type: ANIME) {{ ...show }}
 }}
"""


def _search_query(with_short: bool) -> str:
    """The show search; with a second, shorter search in the same request
    (one HTTP request either way: that's what AniList's rate limit counts)."""
    variables = ["$search: String", "$perPage: Int"]
    pages = [_PAGE.format(alias="full", search="$search")]
    if with_short:
        variables.append("$short: String")
        pages.append(_PAGE.format(alias="short", search="$short"))
    return (
        f"query ({', '.join(variables)}) {{\n{''.join(pages)}}}\n"
        f"fragment show on Media {{{_MEDIA_FIELDS}}}\n"
    )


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


# ── AniList ──────────────────────────────────────────────────────────────────


def _clean_synopsis(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_now = time.monotonic  # the clock of the cooldowns (tests replace it)
# The clock of the disk cache: it must survive restarts and reboots, which
# time.monotonic doesn't (tests replace it)
_wall_now = time.time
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


def clear_caches(disk: bool = False) -> None:
    """Forget remembered lookups, images and AniList's rate limit (tests).

    Memory only, like a restart; `disk` also deletes the saved show details
    and Home page rows (not the covers)."""
    global _busy_until
    _info_cache.clear()
    _image_cache.clear()
    with _busy_lock:
        _busy_until = 0.0
    if disk:
        with contextlib.suppress(OSError):
            for path in INFO_CACHE_DIR.iterdir():
                with contextlib.suppress(OSError):
                    path.unlink()


def fetch_anime_info(title: str, retry_errors: bool = False) -> AnimeInfo | None:
    """Look `title` up on AniList. None if nothing matches well enough.

    Each show is asked once per run, however many cards (episodes, release
    groups, resolutions...) ask for it at once; their titles are compared by
    show_key(). The answer is also saved on disk (INFO_CACHE_DIR) for the
    next runs: found for INFO_TTL, not found for NOT_FOUND_TTL. A recent
    failure is raised again without asking AniList, unless `retry_errors`
    (the user asked again); failures are never saved.

    Raises OSError on network problems.
    """
    title = title.strip()
    key = show_key(title) or title
    return _info_cache.get(key, lambda: _saved_lookup(key, title), retry_errors)


def _saved_lookup(key: str, title: str) -> AnimeInfo | None:
    """From the disk cache, else from AniList (then saved)."""
    hit, info = _read_info(key)
    if hit:
        return info
    info = _lookup(title)  # an error isn't saved: it propagates
    _write_info(key, info)
    return info


def _lookup(title: str) -> AnimeInfo | None:
    # AniList is asked for the show's name; the season and "Movie"/"OVA"
    # pick among its hits. Its first words are searched too: AniList finds
    # nothing for a word that's a little off ("Frieren Beyond Journeys End",
    # from a dotted release name, for "Journey's").
    search = split_title(title).name or title
    short = short_search(search)
    variables = {"search": search, "perPage": SEARCH_CANDIDATES}
    if short:
        variables["short"] = short
    try:
        data = _post(_search_query(bool(short)), variables)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # AniList answers "Not Found." when nothing matches
            return None
        raise
    pages = data.get("data") or {}
    hits, seen = [], set()
    for page in ("full", "short"):
        for media in (pages.get(page) or {}).get("media") or []:
            if not isinstance(media, dict):
                continue
            ident = media.get("siteUrl") or id(media)
            if ident not in seen:
                seen.add(ident)
                hits.append(media)
    candidates = [_candidate(media) for media in hits]
    index = best_match(title, candidates)
    if index is None:
        return None  # nothing close enough: no cover beats a wrong one
    return _to_info(hits[index], title)


def _candidate(media: dict) -> Candidate:
    titles = media.get("title") or {}
    names = (
        titles.get("romaji"),
        titles.get("english"),
        titles.get("native"),
        *(media.get("synonyms") or ()),
    )
    return Candidate(
        names=tuple(name for name in names if isinstance(name, str) and name),
        format=media.get("format") or "",
    )


def _to_info(media: dict, title: str) -> AnimeInfo:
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


# ── Disk cache of show details and Home rows ─────────────────────────────────
#
# INFO_CACHE_DIR/<sha1 of show_key>.json:
#   {"format": 1, "key": show_key, "saved": unix time, "expires": unix time,
#    "info": {AnimeInfo fields} or null (not found)}
# INFO_CACHE_DIR/home.json:
#   {"format": 1, "key": "WINTER 2026", "saved": ..., "expires": ...,
#    "sections": [[heading, [{HomeEntry fields}, ...]], ...]}
# Written to a temporary file, then renamed over the old one. A missing,
# corrupt, expired or other-format file is a miss, never an error.

HOME_FILE = "home.json"
_prune_lock = threading.Lock()
_writes_until_prune = 0  # 0: check on the first write of the run


def _info_path(key: str) -> Path:
    return INFO_CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def _read_json(path: Path, key: str) -> dict | None:
    """A saved entry for `key` that hasn't expired, else None."""
    try:
        with open(path, encoding="utf-8") as file:
            entry = json.load(file)
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("format") != _DISK_FORMAT:
        return None
    saved, expires = entry.get("saved"), entry.get("expires")
    if entry.get("key") != key or not all(
        isinstance(t, (int, float)) for t in (saved, expires)
    ):
        return None
    now = _wall_now()
    # Saved "in the future": the clock was turned back, don't trust the age
    if not saved - 60 <= now < expires:
        return None
    return entry


def _write_json(path: Path, entry: dict) -> None:
    partial = path.with_name(f"{path.name}.{threading.get_ident()}.part")
    try:
        INFO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partial.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, path)  # never a half-written file
    except (OSError, TypeError, ValueError):  # caching is only an optimization
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)


def _aged(seconds: object, age: float) -> int | None:
    """A countdown saved `age` seconds ago, as of now."""
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        return None
    return max(0, seconds - int(age))


def _from_json[T](cls: type[T], data: object) -> T:
    """A dataclass from its saved fields; TypeError/ValueError if they don't
    fit (an old or damaged file)."""
    if not isinstance(data, dict):
        raise TypeError("not an object")
    values = {}
    for f in fields(cls):  # type: ignore[arg-type]
        if f.name not in data:
            continue
        value = data[f.name]
        kind = str(f.type)
        if kind.startswith("tuple"):
            if not isinstance(value, list) or not all(
                isinstance(v, str) for v in value
            ):
                raise ValueError(f.name)
            value = tuple(value)
        elif kind == "str":
            if not isinstance(value, str):
                raise ValueError(f.name)
        elif kind.startswith("int"):
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool)
            ):
                raise ValueError(f.name)
        values[f.name] = value
    return cls(**values)


def _read_info(key: str) -> tuple[bool, AnimeInfo | None]:
    """(hit, info): a saved lookup of `key` (info None: not found)."""
    entry = _read_json(_info_path(key), key)
    if entry is None or "info" not in entry:
        return False, None
    if entry["info"] is None:
        return True, None
    try:
        info = _from_json(AnimeInfo, entry["info"])
    except (TypeError, ValueError):
        return False, None
    if info.next_episode_in is not None:
        age = _wall_now() - entry["saved"]
        info = replace(info, next_episode_in=_aged(info.next_episode_in, age))
    return True, info


def _write_info(key: str, info: AnimeInfo | None) -> None:
    now = _wall_now()
    if info is None:
        ttl = NOT_FOUND_TTL
    else:
        ttl = INFO_TTL
        if info.next_episode_in is not None:  # its countdown goes stale then
            ttl = min(ttl, max(info.next_episode_in, 3600))
    entry = {
        "format": _DISK_FORMAT,
        "key": key,
        "saved": now,
        "expires": now + ttl,
        "info": None if info is None else asdict(info),
    }
    _write_json(_info_path(key), entry)
    _maybe_prune()


def _maybe_prune() -> None:
    """Keep the folder to MAX_INFO_FILES shows: forget the oldest."""
    global _writes_until_prune
    with _prune_lock:
        if _writes_until_prune > 0:
            _writes_until_prune -= 1
            return
        _writes_until_prune = PRUNE_EVERY
        try:
            files = [
                (path.stat().st_mtime, path)
                for path in INFO_CACHE_DIR.iterdir()
                if path.name != HOME_FILE
            ]
        except OSError:
            return
        if len(files) <= MAX_INFO_FILES:
            return
        files.sort(key=lambda item: item[0])
        for _mtime, path in files[: len(files) - PRUNE_TO]:
            with contextlib.suppress(OSError):
                path.unlink()


def _read_home(key: str) -> list[tuple[str, list[HomeEntry]]] | None:
    entry = _read_json(INFO_CACHE_DIR / HOME_FILE, key)
    if entry is None:
        return None
    age = _wall_now() - entry["saved"]
    try:
        sections = []
        for heading, items in entry["sections"]:
            if not isinstance(heading, str) or not isinstance(items, list):
                return None
            entries = []
            for item in items:
                home = _from_json(HomeEntry, item)
                if home.next_episode_in is not None:
                    home = replace(
                        home, next_episode_in=_aged(home.next_episode_in, age)
                    )
                entries.append(home)
            sections.append((heading, entries))
    except (KeyError, TypeError, ValueError):
        return None
    return sections or None


def _write_home(key: str, sections: list[tuple[str, list[HomeEntry]]]) -> None:
    now = _wall_now()
    entry = {
        "format": _DISK_FORMAT,
        "key": key,
        "saved": now,
        "expires": now + HOME_TTL,
        "sections": [
            [heading, [asdict(e) for e in entries]] for heading, entries in sections
        ],
    }
    _write_json(INFO_CACHE_DIR / HOME_FILE, entry)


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

    Saved on disk for HOME_TTL (per season: the rows' filters depend on it),
    so a restart shows them without asking AniList.

    Raises OSError on network problems.
    """
    today = today or datetime.date.today()
    season, year = season_of(today)
    cache_key = f"{season} {year}"
    saved = _read_home(cache_key)
    if saved is not None:
        return saved
    result = _fetch_home_sections(today)
    if result:  # an empty answer isn't worth keeping
        _write_home(cache_key, result)
    return result


def _fetch_home_sections(today: datetime.date) -> list[tuple[str, list[HomeEntry]]]:
    sections = home_sections(today)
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
