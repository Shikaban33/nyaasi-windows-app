"""Find and launch an external video player (mpv or VLC)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def _program_files_paths(relative: str) -> list[Path]:
    roots = {os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")}
    return [Path(root) / relative for root in roots if root]


# name -> (executable looked up on PATH, usual install locations)
_PLAYERS: dict[str, tuple[str, list[Path]]] = {
    "mpv": ("mpv", _program_files_paths("mpv/mpv.exe")),
    "VLC": ("vlc", _program_files_paths("VideoLAN/VLC/vlc.exe")),
}


def find_external_players() -> dict[str, str]:
    """Return installed players as {display name: executable path}."""
    found: dict[str, str] = {}
    for name, (command, locations) in _PLAYERS.items():
        path = shutil.which(command) or next(
            (str(p) for p in locations if p.is_file()), None
        )
        if path:
            found[name] = path
    return found


def open_in_player(executable: str, url: str) -> subprocess.Popen:
    return subprocess.Popen([executable, url])
