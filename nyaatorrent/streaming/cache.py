"""The on-disk stream cache: keeps recently watched episodes up to a size limit.

Each torrent streams into its own top-level file or folder of the cache folder.
When the cache grows past the limit, the least recently watched entries are
deleted first. Sizes are what the files really use on disk: streamed files are
sparse, so a half-downloaded 1.4 GB episode may only use 600 MB.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path


def _allocated_size(path: Path) -> int:
    """Bytes `path` actually uses on disk (less than its size if sparse)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        high = wintypes.DWORD(0)
        get_size = ctypes.windll.kernel32.GetCompressedFileSizeW
        get_size.restype = wintypes.DWORD
        get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        low = get_size(str(path), ctypes.byref(high))
        if low == 0xFFFFFFFF and ctypes.GetLastError() != 0:
            return path.stat().st_size
        return (high.value << 32) + low
    stat = path.stat()
    blocks = getattr(stat, "st_blocks", None)
    return blocks * 512 if blocks is not None else stat.st_size


def _files(entry: Path) -> list[Path]:
    if entry.is_file():
        return [entry]
    return [p for p in entry.rglob("*") if p.is_file()]


def entry_size(entry: Path) -> int:
    total = 0
    for file in _files(entry):
        try:
            total += _allocated_size(file)
        except OSError:
            pass
    return total


def _last_used(entry: Path) -> float:
    try:
        return max([entry.stat().st_mtime, *(f.stat().st_mtime for f in _files(entry))])
    except OSError:
        return 0.0


METADATA_DIR = ".meta"  # saved .torrent files (see engine.StreamSession)


def part_file_name(handle: object) -> str:
    """Top-level name of a torrent's libtorrent part file (".<info hash>.parts",
    next to its folder): the pieces it shares with files not being downloaded.
    Deleting it under a running torrent makes libtorrent fail with "file too
    short" and pause the torrent, so it must be kept with the torrent."""
    return f".{handle.info_hashes().get_best()}.parts"


def _entries(cache_dir: Path) -> list[Path]:
    """Cached torrents: top-level files/folders except the metadata folder."""
    if not cache_dir.is_dir():
        return []
    return [e for e in cache_dir.iterdir() if e.name != METADATA_DIR]


def cache_usage(cache_dir: Path) -> int:
    """Total bytes the cache uses on disk."""
    return sum(entry_size(entry) for entry in _entries(cache_dir))


def mark_used(cache_dir: Path, name: str) -> None:
    """Record that `name` (a top-level cache entry) was just watched."""
    entry = cache_dir / name
    try:
        now = time.time()
        os.utime(entry, (now, now))
    except OSError:
        pass


def _delete(entry: Path) -> bool:
    try:
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        return True
    except OSError:  # e.g. still open: try again next time
        return False


def prune_cache(cache_dir: Path, limit: int, keep: set[str] = frozenset()) -> int:
    """Delete the least recently used entries until the cache fits in `limit`
    bytes (0 empties it). Entries named in `keep` are never deleted. Returns the
    bytes still used."""
    entries = sorted(_entries(cache_dir), key=_last_used)  # oldest first
    sizes = {entry: entry_size(entry) for entry in entries}
    used = sum(sizes.values())
    for entry in entries:
        if used <= limit:
            break
        if entry.name in keep:
            continue
        if _delete(entry):
            used -= sizes[entry]
    if limit == 0 and not keep:
        _delete(cache_dir / METADATA_DIR)  # emptied: drop the saved metadata too
    return used
