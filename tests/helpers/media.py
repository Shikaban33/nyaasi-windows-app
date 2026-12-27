"""The test video for playback tests. Never commit a video into the repo.

NYAATORRENT_TEST_VIDEO points at any short H.264/AAC video; by default the
session scratchpad's sample/tutorial.mp4 is used if it exists. Tests that need
it skip when there is none.
"""

from __future__ import annotations

import os
import struct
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


_MP4_PARENTS = (b"moov", b"trak", b"mdia", b"minf", b"stbl")


def _boxes(data: bytes, start: int, end: int):
    """(type, start, end) of the MP4 boxes in data[start:end]."""
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, start)
        if size == 1:
            size = struct.unpack_from(">Q", data, start + 8)[0]
        elif size == 0:
            size = end - start
        if size < 8:
            return
        yield kind, start, start + size
        start += size


def _shift_chunk_offsets(moov: bytearray, start: int, end: int, delta: int) -> None:
    for kind, a, b in _boxes(bytes(moov), start, end):
        if kind in _MP4_PARENTS:
            _shift_chunk_offsets(moov, a + 8, b, delta)
        elif kind in (b"stco", b"co64"):
            fmt = ">I" if kind == b"stco" else ">Q"
            step = struct.calcsize(fmt)
            count = struct.unpack_from(">I", moov, a + 12)[0]
            for i in range(count):
                at = a + 16 + i * step
                struct.pack_into(
                    fmt, moov, at, struct.unpack_from(fmt, moov, at)[0] + delta
                )


def end_index_folder(count: int = 2, name: str = "EndIndex") -> Path:
    """Like episode_folder(), but each MP4 has its index (the moov box) at
    the END, as a file written without "faststart": a player can't show a
    frame before it has read the file's last bytes. Skips unless the test
    video is an MP4 with the index in front (which is what gets moved)."""
    src = require_video()
    data = src.read_bytes()
    top = {kind: (a, b) for kind, a, b in _boxes(data, 0, len(data))}
    if not {b"ftyp", b"moov", b"mdat"} <= top.keys() or top[b"moov"] > top[b"mdat"]:
        raise unittest.SkipTest("the test video isn't an MP4 with its index in front")
    (fa, fb), (ma, mb), (da, db) = top[b"ftyp"], top[b"moov"], top[b"mdat"]
    moov = bytearray(data[ma:mb])
    _shift_chunk_offsets(moov, 8, len(moov), fb - da)  # mdat now follows ftyp
    folder = TEST_ROOT / "media" / f"{name}-{count}" / name
    folder.mkdir(parents=True, exist_ok=True)
    first = folder / "Show - 01.mp4"
    if not first.exists():
        first.write_bytes(data[fa:fb] + data[da:db] + bytes(moov))
    for i in range(2, count + 1):
        dst = folder / f"Show - {i:02d}.mp4"
        if not dst.exists():
            link_or_copy(first, dst)
    return folder
