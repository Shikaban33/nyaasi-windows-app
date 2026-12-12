from __future__ import annotations

import json
import os
from typing import Any

from project.backend.category_handler import get_subcategories
from project.gui.types import (
    _SIZE_RE,
    _SIZE_UNITS,
    DEFAULT_SETTINGS,
    SEARCH_HISTORY_FILE,
    SETTINGS_FILE,
)


def _write_json(path: str, data: Any) -> None:
    """Write JSON atomically so a crash mid-write can't corrupt the file."""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def load_settings() -> dict[str, Any]:
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {**DEFAULT_SETTINGS, **data}
        except Exception:
            pass
    save_settings(DEFAULT_SETTINGS)
    return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict[str, Any]) -> None:
    _write_json(SETTINGS_FILE, settings)


def load_search_history(limit: int = 20) -> list[str]:
    if not os.path.exists(SEARCH_HISTORY_FILE):
        return []
    try:
        with open(SEARCH_HISTORY_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            return [str(item) for item in data if item][:limit]
    except Exception:
        pass
    return []


def save_search_history(history: list[str]) -> None:
    _write_json(SEARCH_HISTORY_FILE, history)


def parse_size_mib(size_str: str) -> float:
    if not size_str:
        return 0.0
    m = _SIZE_RE.match(str(size_str).replace("\xa0", " ").strip())
    if m:
        return float(m.group(1)) * _SIZE_UNITS.get(m.group(2).lower(), 1.0)
    return 0.0


def safe_int(value: Any) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def truncate(text: str, limit: int) -> str:
    return text[:limit] + "..." if len(text) > limit else text


def _name_to_key(names: dict, name: str) -> Any:
    return next(k for k, v in names.items() if v == name)


def _sub_id_for_name(cat_id: Any, sub_name: str) -> int:
    subs = get_subcategories(cat_id) or {}
    return next((sid for sid, sname in subs.items() if sname == sub_name), 1)
