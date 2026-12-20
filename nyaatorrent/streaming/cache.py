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


# A .meta file is kept this long even with no data of its torrent in the cache:
# it may be from an episode list just opened, or a stream just starting
META_GRACE = 60 * 60  # seconds


GO_SUFFIX = ".go"  # <info hash>.go: a torrent's data from the Go engine


def _metadata(cache_dir: Path) -> dict[Path, tuple[str, ...]]:
    """Saved .torrent files -> the cache entries of their torrent: its folder
    name and part file (libtorrent), and its "<info hash>.go" folder (the Go
    engine, see go_engine)."""
    import libtorrent as lt

    found = {}
    meta_dir = cache_dir / METADATA_DIR
    if not meta_dir.is_dir():
        return found
    for path in meta_dir.iterdir():
        if path.suffix != ".torrent":
            continue
        try:
            info = lt.torrent_info(str(path))
        except RuntimeError:
            continue  # corrupt (or being written): stream_params deletes those
        found[path] = (
            info.name(),
            f".{info.info_hashes().get_best()}.parts",
            f"{info.info_hashes().v1}{GO_SUFFIX}",
        )
    return found


def prune_cache(cache_dir: Path, limit: int, keep: set[str] = frozenset()) -> int:
    """Delete the least recently used entries until the cache fits in `limit`
    bytes (0 empties it). Entries named in `keep` are never deleted. Returns the
    bytes still used.

    A torrent's folder and its part file go together (when its metadata is
    saved, which names both), so neither is left behind without the other.
    Saved metadata stays as long as any of its torrent's entries (the Go
    engine's "<info hash>.go" folder too) is cached or kept; a Go folder that
    is deleted takes its metadata with it. Saved metadata of torrents no
    longer in the cache goes too (after a while, see META_GRACE); temporary
    files in there as well."""
    entries = _entries(cache_dir)
    metadata = _metadata(cache_dir)
    by_name = {entry.name: entry for entry in entries}
    groups: dict[Path, list[Path]] = {entry: [entry] for entry in entries}
    for name, part_name, _go_name in metadata.values():
        if name in by_name and part_name in by_name and name != part_name:
            folder, part = by_name[name], by_name[part_name]
            if part in groups and folder in groups:
                groups[folder] += groups.pop(part)
    units = list(groups.values())
    sizes = {id(unit): sum(entry_size(entry) for entry in unit) for unit in units}
    used = sum(sizes.values())
    units.sort(key=lambda unit: max(_last_used(entry) for entry in unit))
    deleted_go: set[str] = set()
    for unit in units:  # oldest first
        if used <= limit:
            break
        if any(entry.name in keep for entry in unit):
            continue
        if all([_delete(entry) for entry in unit]):
            used -= sizes[id(unit)]
            deleted_go.update(e.name for e in unit if e.name.endswith(GO_SUFFIX))
        else:  # partly deleted: count what's left
            used -= sizes[id(unit)] - sum(entry_size(e) for e in unit if e.exists())
    if limit == 0 and not keep:
        _delete(cache_dir / METADATA_DIR)  # emptied: drop the saved metadata too
        return used
    _prune_metadata(cache_dir, metadata, keep, deleted_go)
    return used


def _prune_metadata(
    cache_dir: Path,
    metadata: dict[Path, tuple[str, ...]],
    keep: set[str],
    deleted_go: set[str] = frozenset(),
) -> None:
    """Delete saved metadata of torrents with nothing left in the cache: at
    once with the Go folder just deleted (`deleted_go`), else after
    META_GRACE."""
    meta_dir = cache_dir / METADATA_DIR
    if not meta_dir.is_dir():
        return
    present = {entry.name for entry in _entries(cache_dir)} | set(keep)
    old = time.time() - META_GRACE
    for path in meta_dir.iterdir():
        names = metadata.get(path)
        went_with_go = names is not None and deleted_go.intersection(names)
        try:
            if path.stat().st_mtime > old and not went_with_go:
                continue
        except OSError:
            continue
        if names is not None and present.intersection(names):
            continue  # its torrent is still cached (or in use)
        _delete(path)  # orphaned, corrupt or a leftover temporary file
