"""Favorites and watch progress ("last watched episode"), saved as JSON.

Torrents are identified by their info-hash, taken from the magnet link, so a
favorite or a saved position still matches when the same torrent shows up in
a different search.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.storage import read_json, write_json

FAVORITES_FILE = Path.home() / ".nyaatorrent_favorites.json"
WATCH_HISTORY_FILE = Path.home() / ".nyaatorrent_watch_history.json"

# An episode counts as finished when stopped this close to its end
FINISHED_MARGIN_MS = 60_000

_BTIH_RE = re.compile(r"xt=urn:btih:([0-9a-zA-Z]+)")


def torrent_key(magnet: str) -> str:
    """The torrent's info-hash from its magnet link (or the link itself)."""
    match = _BTIH_RE.search(magnet)
    return match.group(1).lower() if match else magnet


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
            **result.model_dump(),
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
        return [
            SearchResult(**{k: v for k, v in data.items() if k != "added"})
            for _key, data in items
        ]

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
