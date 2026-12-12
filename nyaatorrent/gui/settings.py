"""User settings and search history, stored as JSON in the home directory."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SETTINGS_FILE = Path.home() / ".nyaatorrent_settings.json"
SEARCH_HISTORY_FILE = Path.home() / ".nyaatorrent_search_history.json"
SEARCH_HISTORY_LIMIT = 20

# Choices offered in the UI
SORT_OPTIONS = ["Default", "Size", "Seeders", "Leechers"]
LIMIT_OPTIONS = ["10", "20", "50", "100"]
CONCURRENT_DOWNLOAD_OPTIONS = list(range(1, 11))

DEFAULT_DOWNLOAD_DIR = str(Path.home() / "Downloads")

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "default_category": "Anime",
    "default_subcategory": "English-translated",
    "default_limit": "20",
    "default_sort": "Default",
    "sort_ascending": False,
    "download_path": DEFAULT_DOWNLOAD_DIR,
    "max_concurrent_downloads": 2,
}


def load_settings() -> dict[str, Any]:
    data = _read_json(SETTINGS_FILE)
    if isinstance(data, dict):
        return {**DEFAULT_SETTINGS, **data}
    save_settings(DEFAULT_SETTINGS)
    return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict[str, Any]) -> None:
    _write_json(SETTINGS_FILE, settings)


def load_search_history() -> list[str]:
    data = _read_json(SEARCH_HISTORY_FILE)
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if item][:SEARCH_HISTORY_LIMIT]


def save_search_history(history: list[str]) -> None:
    _write_json(SEARCH_HISTORY_FILE, history[:SEARCH_HISTORY_LIMIT])


def _read_json(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data: Any) -> None:
    """Write JSON atomically so a crash mid-write can't corrupt the file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass
