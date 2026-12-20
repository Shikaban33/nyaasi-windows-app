"""The test video for playback tests. Never commit a video into the repo.

NYAATORRENT_TEST_VIDEO points at any short H.264/AAC video; by default the
session scratchpad's sample/tutorial.mp4 is used if it exists. Tests that need
it skip when there is none.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from helpers import TEST_ROOT
from helpers.seeder import link_or_copy

DEFAULT_VIDEO = Path(
    r"C:\Users\Shikabane\AppData\Local\Temp\claude\s\042666025281\scratchpad"
    r"\sample\tutorial.mp4"
)


def video_path() -> Path | None:
    env = os.environ.get("NYAATORRENT_TEST_VIDEO")
    path = Path(env) if env else DEFAULT_VIDEO
    return path if path.is_file() else None


def require_video() -> Path:
    """The test video, or skip the test."""
    path = video_path()
    if path is None:
        raise unittest.SkipTest(
            "no test video: set NYAATORRENT_TEST_VIDEO to a short .mp4"
        )
    return path


def episode_folder(count: int = 3, name: str = "Show", spaces: bool = True) -> Path:
    """A batch folder "<name>/Show - 01.mp4"... made of the test video
    (hard links, so no copies). Names have spaces on purpose: VLC needs the
    URL FullyEncoded (a past bug)."""
    src = require_video()
    folder = TEST_ROOT / "media" / f"{name}-{count}" / name
    folder.mkdir(parents=True, exist_ok=True)
    sep = " - " if spaces else "_"
    for i in range(1, count + 1):
        dst = folder / f"Show{sep}{i:02d}{src.suffix}"
        if not dst.exists():
            link_or_copy(src, dst)
    return folder
