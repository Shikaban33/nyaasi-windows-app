"""User settings and search history, stored as JSON in the home directory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nyaatorrent.backend.storage import read_json, write_json

SETTINGS_FILE = Path.home() / ".nyaatorrent_settings.json"
SEARCH_HISTORY_FILE = Path.home() / ".nyaatorrent_search_history.json"
# Unfinished downloads, continued when the app starts again
DOWNLOADS_FILE = Path.home() / ".nyaatorrent_downloads.json"
SEARCH_HISTORY_LIMIT = 20

# Choices offered in the UI
SORT_BEST = "Best"  # release-picker's ranking (backend.release_checks.best_order)
SORT_OPTIONS = ["Default", SORT_BEST, "Size", "Seeders", "Leechers"]
LIMIT_OPTIONS = ["10", "20", "50", "100"]
CONCURRENT_DOWNLOAD_OPTIONS = list(range(1, 11))

# Preferred track languages in the player (names as Qt's QLocale spells them)
TRACK_LANGUAGES = [
    "Japanese",
    "English",
    "Chinese",
    "Korean",
    "Spanish",
    "Portuguese",
    "French",
    "German",
    "Italian",
    "Russian",
    "Arabic",
    "Indonesian",
    "Vietnamese",
    "Thai",
    "Polish",
    "Lithuanian",
]
AUDIO_FILE_DEFAULT = "File default"
SUBTITLES_OFF = "Off"
SUBTITLES_FIRST = "First track"
AUDIO_LANGUAGE_OPTIONS = [AUDIO_FILE_DEFAULT, *TRACK_LANGUAGES]
SUBTITLE_LANGUAGE_OPTIONS = [SUBTITLES_OFF, SUBTITLES_FIRST, *TRACK_LANGUAGES]

# Interface size, in percent of normal (applied at startup)
UI_SCALE_OPTIONS = ["70%", "80%", "90%", "100%", "110%", "125%", "140%", "160%"]

# The built-in player's engine (VLC when its files are found)
PLAYER_VLC = "VLC (plays everything)"
PLAYER_QT = "Qt (lighter)"
VIDEO_PLAYER_OPTIONS = [PLAYER_VLC, PLAYER_QT]
# Streaming buffer: MB downloaded before playback starts
BUFFER_SIZE_OPTIONS = ["2 MB", "5 MB", "10 MB", "20 MB", "50 MB"]
DEFAULT_BUFFER_SIZE = "5 MB"


def buffer_bytes(option: str) -> int:
    """Bytes for a BUFFER_SIZE_OPTIONS entry (the default if unrecognized)."""
    text = option if option in BUFFER_SIZE_OPTIONS else DEFAULT_BUFFER_SIZE
    return int(text.split()[0]) * 1024 * 1024


# Streaming read-ahead: how much video to keep downloading ahead of playback
READ_AHEAD_OPTIONS = {
    "30 seconds": 30,
    "1 minute": 60,
    "2 minutes": 120,
    "5 minutes": 300,
}
DEFAULT_READ_AHEAD = "1 minute"


def read_ahead_seconds(option: str) -> int:
    return READ_AHEAD_OPTIONS.get(option, READ_AHEAD_OPTIONS[DEFAULT_READ_AHEAD])


# Stream cache: how much watched video to keep on disk (0 = delete on Stop)
CACHE_OFF = "Off (delete when stopped)"
CACHE_SIZE_OPTIONS = {CACHE_OFF: 0, "2 GB": 2, "5 GB": 5, "10 GB": 10, "20 GB": 20}
DEFAULT_CACHE_SIZE = CACHE_OFF


def cache_limit_bytes(option: str) -> int:
    return CACHE_SIZE_OPTIONS.get(option, 0) * 1024**3


DEFAULT_DOWNLOAD_DIR = str(Path.home() / "Downloads")

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "default_category": "Anime",
    "default_subcategory": "English-translated",
    "default_limit": "20",
    "default_sort": "Default",
    "search_filter": "No filter",
    "sort_ascending": False,
    "download_path": DEFAULT_DOWNLOAD_DIR,
    "max_concurrent_downloads": 2,
    "audio_language": AUDIO_FILE_DEFAULT,
    "subtitle_language": SUBTITLES_FIRST,
    "auto_play_next": True,  # start the next episode of a batch when one ends
    # Opening a result's details or episodes gets its torrent ready to play
    # (connects to peers, fetches the start): Watch then starts almost at once
    "prewarm_torrents": True,
    # Lighter app: no AniList (covers, details, Home page) and no smooth scrolling
    "lite_mode": False,
    "ui_scale": "100%",
    "video_player": PLAYER_VLC,
    "buffer_size": DEFAULT_BUFFER_SIZE,
    "read_ahead": DEFAULT_READ_AHEAD,
    "cache_size": DEFAULT_CACHE_SIZE,
    # Search results by release group (chips, headers, merged qualities)
    "group_results": True,
    # Release groups the user hid from search results: {group key: name}
    "hidden_groups": {},
}


# Settings of older versions that are gone (subtitles now have one fixed style)
OBSOLETE_SETTINGS = (
    "custom_subtitles",
    "subtitle_color",
    "subtitle_background",
    "subtitle_edge",
    "subtitle_size",
)


def load_settings() -> dict[str, Any]:
    data = read_json(SETTINGS_FILE)
    if isinstance(data, dict):
        for key in OBSOLETE_SETTINGS:
            data.pop(key, None)
        return {**DEFAULT_SETTINGS, **data}
    save_settings(DEFAULT_SETTINGS)
    return dict(DEFAULT_SETTINGS)


def hidden_groups(settings: dict[str, Any]) -> dict[str, str]:
    """The hidden release groups, {ReleaseGroup.key: name as written}; a
    hand-edited list of keys is read too."""
    data = settings.get("hidden_groups")
    if isinstance(data, dict):
        return {str(k): str(v or k) for k, v in data.items() if k}
    if isinstance(data, list):
        return {str(k): str(k) for k in data if k}
    return {}


def save_settings(settings: dict[str, Any]) -> None:
    write_json(SETTINGS_FILE, settings)


def load_search_history() -> list[str]:
    data = read_json(SEARCH_HISTORY_FILE)
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if item][:SEARCH_HISTORY_LIMIT]


def save_search_history(history: list[str]) -> None:
    write_json(SEARCH_HISTORY_FILE, history[:SEARCH_HISTORY_LIMIT])


def load_downloads() -> list[dict[str, Any]]:
    """Unfinished downloads: [{"magnet", "name", "folder", "paused",
    "disk_name"}] (disk_name: the torrent's own name, "" if not known yet)."""
    data = read_json(DOWNLOADS_FILE)
    if not isinstance(data, list):
        return []
    downloads = []
    for item in data:
        if not isinstance(item, dict):
            continue
        magnet, folder = item.get("magnet"), item.get("folder")
        if (
            isinstance(magnet, str)
            and magnet.startswith("magnet:?")
            and isinstance(folder, str)
            and folder
        ):
            downloads.append(
                {
                    "magnet": magnet,
                    "name": str(item.get("name") or "Unknown"),
                    "folder": folder,
                    "paused": bool(item.get("paused")),
                    "disk_name": str(item.get("disk_name") or ""),
                }
            )
    return downloads


def save_downloads(downloads: list[dict[str, Any]]) -> None:
    write_json(DOWNLOADS_FILE, downloads)
