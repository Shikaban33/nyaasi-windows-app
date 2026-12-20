"""Play videos that are already downloaded.

LocalSource has the same interface as StreamSession, so the player and the
local HTTP server treat a downloaded file or folder exactly like a stream that
is already 100% complete. It never deletes anything.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from nyaatorrent.streaming.engine import VIDEO_EXTENSIONS, StreamClosedError, VideoFile


def find_videos(path: str | os.PathLike[str]) -> list[VideoFile]:
    """Video files at `path` (a file, or a folder searched recursively)."""
    root = Path(path)
    if root.is_file():
        files = [root] if root.suffix.lower() in VIDEO_EXTENSIONS else []
        base = root.parent
    elif root.is_dir():
        files = [
            p
            for p in root.rglob("*")
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        ]
        base = root.parent
    else:
        return []
    videos = [
        VideoFile(i, str(p.relative_to(base)), p.stat().st_size)
        for i, p in enumerate(files)
    ]
    from nyaatorrent.streaming.episodes import order_episodes  # noqa: PLC0415

    # Same order as the episode list and torrents ("2" before "10", extras last)
    return order_episodes(sorted(videos, key=lambda v: v.path.lower()))


def has_videos(path: str | os.PathLike[str]) -> bool:
    return bool(find_videos(path))


class LocalSource:
    """A downloaded file or folder, read straight from disk."""

    is_local = True

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)
        self._base = self._path.parent
        self._videos = find_videos(self._path)
        self._closed = threading.Event()
        self.file: VideoFile | None = None

    def has_metadata(self) -> bool:
        return True

    def name(self) -> str:
        return self._path.name

    def video_files(self) -> list[VideoFile]:
        return list(self._videos)

    def select(self, video: VideoFile, start_fraction: float = 0.0) -> None:
        self.file = video

    def read(self, offset: int, length: int) -> bytes:
        if self._closed.is_set() or self.file is None:
            raise StreamClosedError("Stream closed")
        with open(self._base / self.file.path, "rb") as fh:
            fh.seek(offset)
            return fh.read(length)

    def prebuffer_status(self) -> tuple[int, int, bool]:
        return 0, 0, True  # everything is already on disk

    def stats(self) -> dict[str, float]:
        return {"speed_mb": 0.0, "peers": 0, "seeds": 0, "downloaded_pct": 100.0}

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self, delete_files: bool = False) -> None:
        """Stop serving. The files are the user's downloads: never deleted."""
        self._closed.set()
