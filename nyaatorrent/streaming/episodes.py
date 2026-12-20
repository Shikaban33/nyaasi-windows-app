"""List a torrent's episodes without waiting for peers.

Nyaa serves the .torrent file of every upload, and that file already has the
file list. It is also saved where StreamSession looks for metadata, so
watching an episode afterwards starts without fetching it from peers.
"""

from __future__ import annotations

import os
import re
import urllib.request
from pathlib import Path, PurePath
from urllib.parse import urlparse

import libtorrent as lt

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.streaming.engine import METADATA_DIR_NAME, VideoFile, video_files_of

TIMEOUT = 20  # seconds
MAX_TORRENT_BYTES = 20 * 1024 * 1024  # .torrent files are KBs; refuse anything huge
_VIEW_URL_RE = re.compile(r"^(https?://[^/]+)/view/(\d+)")
_NYAA_HOSTS = {"nyaa.si", "sukebei.nyaa.si"}
# Episode ordering (see order_episodes). Matched against whole words of a name
_SAMPLE_RE = re.compile(r"samples?")
_SPECIAL_RE = re.compile(r"(sp|sps|specials?|ova|ovas|oad|ona|s00e\d+)\d*")
_EXTRA_RE = re.compile(
    r"(nc|ncop|nced|op|ed|creditless|menu|menus|pv|cm|cms|preview|previews"
    r"|trailer|trailers|teaser|extras?|bonus|omake|scans?)\d*"
)
# An episode's own title ("S01E05 - Ed's Special Day", "Show - 05 - Free
# Sample") isn't a hint: only what comes before it in the file name counts
_EPISODE_TITLE_RE = re.compile(
    r"((?<![a-z0-9])s(?!00e)\d{1,2}e\d{1,4}(?![a-z0-9])|\s-\s\d{1,4}(v\d+)?\s-\s).*"
)
_WORD_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_NUMBER_RE = re.compile(r"(\d+)")


def _nyaa_https(url: str) -> str | None:
    """`url` as https if it points at Nyaa itself; None for any other host
    (the link comes from scraped data: never fetch from elsewhere)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in _NYAA_HOSTS:
        return None
    return parsed._replace(scheme="https", netloc=parsed.hostname).geturl()


def torrent_url(result: SearchResult) -> str | None:
    """The .torrent link: the search's download_url, or derived from the page
    URL ("https://nyaa.si/view/123" -> ".../download/123.torrent")."""
    if result.download_url and (url := _nyaa_https(result.download_url)):
        return url
    match = _VIEW_URL_RE.match(result.url.strip())
    if match:
        return _nyaa_https(f"{match.group(1)}/download/{match.group(2)}.torrent")
    return None


def info_hash(magnet: str) -> str:
    """The magnet's v1 info hash as hex ("" if it isn't a valid magnet)."""
    try:
        return str(lt.parse_magnet_uri(magnet).info_hashes.v1)
    except RuntimeError:
        return ""


def fetch_torrent(url: str, magnet: str, cache_dir: Path) -> lt.torrent_info:
    """Download and parse a .torrent from Nyaa. When it is the magnet's torrent
    it is saved where StreamSession looks for metadata (and read from there
    next time). Raises OSError. Blocks: run it off the GUI thread."""
    expected = info_hash(magnet)
    meta = cache_dir / METADATA_DIR_NAME / f"{expected}.torrent"
    if expected and meta.is_file():
        try:
            return lt.torrent_info(str(meta))
        except RuntimeError:
            meta.unlink(missing_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "NyaaTorrent"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_TORRENT_BYTES + 1)
    if len(data) > MAX_TORRENT_BYTES:
        raise OSError("Nyaa didn't send a valid torrent file.")
    try:
        info = lt.torrent_info(lt.bdecode(data))
    except (RuntimeError, TypeError) as exc:
        raise OSError("Nyaa didn't send a valid torrent file.") from exc
    if expected and str(info.info_hashes().v1) == expected:
        _write_metadata(cache_dir, expected, data)
    return info


def save_metadata(cache_dir: Path, info: lt.torrent_info) -> None:
    """Save a torrent's file list where StreamSession looks for metadata
    (unless it is there already), so watching it starts without peers."""
    key = str(info.info_hashes().v1)
    if (cache_dir / METADATA_DIR_NAME / f"{key}.torrent").is_file():
        return
    try:
        data = lt.bencode(lt.create_torrent(info).generate())
    except RuntimeError:
        return
    _write_metadata(cache_dir, key, data)


def _write_metadata(cache_dir: Path, key: str, data: bytes) -> None:
    """Write a .meta file whole or not at all: a half-written one read at
    the same time (by stream_params) would count as corrupt and be deleted."""
    meta = cache_dir / METADATA_DIR_NAME / f"{key}.torrent"
    tmp = meta.with_name(f"{meta.name}.{os.getpid()}.{id(data)}.tmp")
    try:
        meta.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, meta)
    except OSError:  # only saves the metadata wait later
        tmp.unlink(missing_ok=True)


def list_episodes(result: SearchResult, cache_dir: Path) -> list[VideoFile]:
    """The result's video files: the same list (and paths) the player gets.

    Raises OSError if Nyaa can't be reached or sends something that isn't a
    torrent. Blocks: run it off the GUI thread.
    """
    url = torrent_url(result)
    if not url:
        raise OSError("This torrent has no Nyaa page to get its episodes from.")
    return order_episodes(video_files_of(fetch_torrent(url, result.magnet, cache_dir)))


def order_episodes(videos: list[VideoFile]) -> list[VideoFile]:
    """Episodes in watching order: numbers compared as numbers ("2" before
    "10", "Season 2" before "Season 10", S01E02 by season then episode), the
    episodes first, then specials (SP, OVA, a "Specials" folder), then extras
    (NCOP/NCED, PVs, menus, an "Extras" folder). Samples are left out, unless
    there is nothing else."""
    kept = [v for v in videos if _kind(v.path) != _SAMPLE] or list(videos)
    return sorted(kept, key=lambda v: (_kind(v.path), _natural_key(v.path)))


_EPISODE, _SPECIAL, _EXTRA, _SAMPLE = range(4)


def _kind(path: str) -> int:
    parts = PurePath(path).parts
    # The top folder is the torrent's name ("Show + OVA + Extras"): not a hint
    if len(parts) > 1:
        parts = parts[1:]
    words = set()
    for part in parts:
        stem = part.lower()
        if part == parts[-1]:
            stem = _EPISODE_TITLE_RE.sub("", PurePath(part).stem.lower())
        words.update(w for w in _WORD_SPLIT_RE.split(stem) if w)
    if any(_SAMPLE_RE.fullmatch(w) for w in words):
        return _SAMPLE
    if any(_EXTRA_RE.fullmatch(w) for w in words):
        return _EXTRA
    if any(_SPECIAL_RE.fullmatch(w) for w in words):
        return _SPECIAL
    return _EPISODE


def _natural_key(path: str) -> list[str | int]:
    """Text compared case-insensitively, numbers by value (alternating:
    text, number, text...)."""
    chunks = _NUMBER_RE.split(path.lower())
    return [int(c) if i % 2 else c for i, c in enumerate(chunks)]
