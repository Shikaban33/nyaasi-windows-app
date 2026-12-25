"""Favorites and watch progress ("last watched episode"), saved as JSON.

Torrents are identified by their info-hash, taken from the magnet link, so a
favorite or a saved position still matches when the same torrent shows up in
a different search.
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path
from typing import Any

from release_picker import info_hash_of

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.storage import read_json, write_json

FAVORITES_FILE = Path.home() / ".nyaatorrent_favorites.json"
WATCH_HISTORY_FILE = Path.home() / ".nyaatorrent_watch_history.json"

# Saved favorite keys that are SearchResult fields (others, like "added" or
# keys from older versions, are skipped when loading)
_RESULT_FIELDS = frozenset(f.name for f in dataclasses.fields(SearchResult))

# An episode counts as finished when stopped this close to its end
FINISHED_MARGIN_MS = 60_000


def torrent_key(magnet: str) -> str:
    """The torrent's info-hash from its magnet link (release-picker's
    info_hash_of), or the link itself."""
    return info_hash_of(magnet) or magnet


def is_finished(progress: dict[str, Any]) -> bool:
    return progress["position"] >= progress["duration"] - FINISHED_MARGIN_MS


class Library:
    def __init__(self) -> None:
        favorites = read_json(FAVORITES_FILE)
        history = read_json(WATCH_HISTORY_FILE)
        # info-hash -> SearchResult fields + "added" timestamp
        self._favorites: dict[str, dict[str, Any]] = (
            favorites if isinstance(favorites, dict) else {}
        )
        # info-hash -> {"title", "episode", "episode_name", "position",
        #               "duration", "updated"}
        self._history: dict[str, dict[str, Any]] = (
            history if isinstance(history, dict) else {}
        )

    # ── Favorites ─────────────────────────────────────────────────────────────

    def is_favorite(self, magnet: str) -> bool:
        return torrent_key(magnet) in self._favorites

    def add_favorite(self, result: SearchResult) -> None:
        self._favorites[torrent_key(result.magnet)] = {
            **dataclasses.asdict(result),
            "added": time.time(),
        }
        write_json(FAVORITES_FILE, self._favorites)

    def remove_favorite(self, magnet: str) -> None:
        if self._favorites.pop(torrent_key(magnet), None) is not None:
            write_json(FAVORITES_FILE, self._favorites)

    def favorites(self) -> list[SearchResult]:
        """Favorites, most recently watched (or added) first."""

        def recency(item: tuple[str, dict[str, Any]]) -> float:
            key, data = item
            watched = self._history.get(key, {}).get("updated", 0)
            return max(watched, data.get("added", 0))

        items = sorted(self._favorites.items(), key=recency, reverse=True)
        results = []
        for _key, data in items:
            try:
                fields = {k: v for k, v in data.items() if k in _RESULT_FIELDS}
                results.append(SearchResult(**fields))
            except TypeError:
                continue  # a field missing (hand-edited file): skip, don't crash
        return results

    # ── Watch progress ────────────────────────────────────────────────────────

    def last_watched(self, magnet: str) -> dict[str, Any] | None:
        return self._history.get(torrent_key(magnet))

    def save_progress(
        self,
        magnet: str,
        title: str,
        episode_path: str,
        episode_name: str,
        position: int,
        duration: int,
    ) -> None:
        self._history[torrent_key(magnet)] = {
            "title": title,
            "episode": episode_path,
            "episode_name": episode_name,
            "position": position,
            "duration": duration,
            "updated": time.time(),
        }
        write_json(WATCH_HISTORY_FILE, self._history)
