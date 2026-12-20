"""Small .torrent files made on the fly (no network, no seeding)."""

from __future__ import annotations

import random
from pathlib import Path

import libtorrent as lt


def make_torrent(
    folder: Path, names, piece: int = 16 * 1024, seed: int = 1, top: str = "Show"
) -> tuple[lt.torrent_info, bytes]:
    """Write random files `names` under folder/top and return (info, bytes).
    Sizes are unaligned, so neighbouring files share a piece."""
    rnd = random.Random(seed)
    root = folder / top
    root.mkdir(parents=True)
    for name in names:
        (root / name).write_bytes(rnd.randbytes(rnd.randint(20, 40) * piece + 77))
    fs = lt.file_storage()
    lt.add_files(fs, str(root))
    ct = lt.create_torrent(fs, piece, flags=lt.create_torrent.v1_only)
    lt.set_piece_hashes(ct, str(folder))
    data = lt.bencode(ct.generate())
    return lt.torrent_info(lt.bdecode(data)), data
