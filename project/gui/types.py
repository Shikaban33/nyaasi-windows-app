from __future__ import annotations

import os
import re
from typing import Any

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".nyaatorrent_settings.json")
SEARCH_HISTORY_FILE = os.path.join(
    os.path.expanduser("~"), ".nyaatorrent_search_history.json"
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "default_category": "Anime",
    "default_subcategory": "English-translated",
    "default_limit": "20",
    "default_sort": "Default",
    "sort_ascending": False,
    "download_path": os.path.join(os.path.expanduser("~"), "Downloads"),
    "max_concurrent_downloads": 2,
}

CONCURRENT_DOWNLOADS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

_SIZE_UNITS: dict[str, float] = {
    "b": 1 / (1024**2),
    "kb": 1 / 1024,
    "kib": 1 / 1024,
    "mb": 1,
    "mib": 1,
    "gb": 1024,
    "gib": 1024,
    "tb": 1024**2,
    "tib": 1024**2,
}
_SIZE_RE = re.compile(r"([\d.]+)\s*(\w+)")
