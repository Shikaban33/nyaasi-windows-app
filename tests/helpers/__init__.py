"""Shared test setup. Import this FIRST in every test module (before anything
from nyaatorrent): it points HOME, USERPROFILE, TEMP and TMP at a fresh temp
folder for the whole test run, so the app's ~/.nyaatorrent_*.json files, the
resume folder and the stream cache never touch the user's real ones.

The app computes those paths at import time (Path.home(), tempfile), which is
why the order matters; importing this after nyaatorrent raises at once.

Env vars:
    NYAATORRENT_SLOW=1       run the slower integration tests (local seeder,
                             playback, real MainWindow)
    NYAATORRENT_NETWORK=1    also run the few tests that talk to nyaa.si and a
                             real swarm
    NYAATORRENT_TEST_VIDEO   video file for playback tests (default:
                             the session scratchpad's sample/tutorial.mp4)
    NYAATORRENT_KEEP_TEST_HOME=1  keep the temp HOME after the run (debugging)

It also sets NYAATORRENT_NO_AUDIO=1 for the whole run: VLC then plays into
its dummy audio output (--aout=adummy). Never silence VLC with volume 0 or
mute: VLC applies those to Windows' per-app audio session, which Windows
remembers for python.exe, and the user's real app lost its sound that way.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

if any(
    name == "nyaatorrent" or name.startswith("nyaatorrent.") for name in sys.modules
):
    raise RuntimeError(
        "tests.helpers must be imported before nyaatorrent (it isolates HOME/TEMP)"
    )

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

REAL_TEMP = Path(tempfile.gettempdir())
TEST_ROOT = Path(tempfile.mkdtemp(prefix="nyaatorrent-tests-"))
HOME = TEST_ROOT / "home"
TEMP = TEST_ROOT / "temp"
HOME.mkdir()
TEMP.mkdir()
for _var in ("HOME", "USERPROFILE"):
    os.environ[_var] = str(HOME)
for _var in ("TEMP", "TMP"):
    os.environ[_var] = str(TEMP)
tempfile.tempdir = None  # recomputed from TEMP on next use
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ["NYAATORRENT_NO_AUDIO"] = "1"  # VLC: dummy audio output, see above
assert Path.home() == HOME, Path.home()
assert Path(tempfile.gettempdir()) == TEMP, tempfile.gettempdir()


def _cleanup() -> None:
    if os.environ.get("NYAATORRENT_KEEP_TEST_HOME") == "1":
        print(f"[tests] kept test home: {TEST_ROOT}", file=sys.stderr)
        return
    shutil.rmtree(TEST_ROOT, ignore_errors=True)


atexit.register(_cleanup)

SLOW = os.environ.get("NYAATORRENT_SLOW") == "1"
NETWORK = os.environ.get("NYAATORRENT_NETWORK") == "1"

slow = unittest.skipUnless(SLOW, "slow integration test: set NYAATORRENT_SLOW=1")
network = unittest.skipUnless(
    NETWORK, "talks to nyaa.si / a real swarm: set NYAATORRENT_NETWORK=1"
)

MB = 1024 * 1024


def check_isolated() -> None:
    """Fail loudly if the app's data paths escaped the temp HOME/TEMP."""
    from nyaatorrent.backend import library, torrent_service
    from nyaatorrent.gui import settings
    from nyaatorrent.streaming import player

    for path in (
        settings.SETTINGS_FILE,
        settings.DOWNLOADS_FILE,
        settings.SEARCH_HISTORY_FILE,
        library.FAVORITES_FILE,
        library.WATCH_HISTORY_FILE,
        torrent_service.RESUME_DIR,
        player.STREAM_CACHE_DIR,
    ):
        assert TEST_ROOT in Path(path).parents, f"not isolated: {path}"


def fresh_dir(name: str) -> Path:
    """An empty folder under the test root (removed first if it exists)."""
    path = TEST_ROOT / "work" / name
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    return path
