"""Stream cache pruning (streaming.cache.prune_cache).

Guards: LRU order and `keep`; a torrent's folder and its ".<hash>.parts" file
go (or stay) together - deleting the .parts file under a running torrent
makes libtorrent fail with file_too_short and pause it (the 0-peers bug);
saved metadata (.meta) kept while its torrent is cached, orphans and temp
files removed only after META_GRACE. The Go engine's "<info hash>.go"
folders: their metadata stays with them (also when kept by a stream), and
goes with them when they are pruned.
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from helpers.torrents import make_torrent

from nyaatorrent.streaming import cache
from nyaatorrent.streaming.cache import METADATA_DIR, part_file_name, prune_cache
from nyaatorrent.streaming.episodes import save_metadata


def age(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


class PruneCache(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        self.cache = self.dir / "streams"
        self.cache.mkdir()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def entry(self, name, size, ago):
        path = self.cache / name
        if name.endswith((".mkv", ".parts")):
            path.write_bytes(os.urandom(size))
        else:
            path.mkdir()
            (path / "a.mkv").write_bytes(os.urandom(size))
            age(path / "a.mkv", ago)
        age(path, ago)
        return path

    def names(self):
        return sorted(p.name for p in self.cache.iterdir())

    def test_lru_and_keep(self):
        self.entry("old", 100_000, 300)
        self.entry("mid", 100_000, 200)
        self.entry("new", 100_000, 100)
        used = prune_cache(self.cache, 250_000, keep={"old"})
        self.assertEqual(self.names(), ["new", "old"])  # mid went: old is kept
        self.assertLessEqual(used, 250_000)

    def test_folder_and_part_file_go_together(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv", "b.mkv"])
        save_metadata(self.cache, info)
        part = f".{info.info_hashes().get_best()}.parts"
        self.entry("Show", 100_000, 500)
        self.entry(part, 10_000, 10)  # recently written, but with an old folder
        self.entry("other", 100_000, 5)
        prune_cache(self.cache, 150_000)
        self.assertEqual(self.names(), [METADATA_DIR, "other"])

    def test_part_file_of_kept_torrent_survives(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv", "b.mkv"])
        save_metadata(self.cache, info)
        part = f".{info.info_hashes().get_best()}.parts"
        self.entry("Show", 100_000, 500)
        self.entry(part, 10_000, 500)
        prune_cache(self.cache, 0, keep={"Show", part})
        self.assertTrue((self.cache / part).exists())
        self.assertTrue((self.cache / "Show").exists())
        self.assertTrue(any((self.cache / METADATA_DIR).iterdir()))  # still needed

    def test_orphan_metadata_and_temp_files_go_after_grace(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv"])
        save_metadata(self.cache, info)
        meta_dir = self.cache / METADATA_DIR
        meta = next(meta_dir.iterdir())
        tmp = meta_dir / "x.torrent.1.2.tmp"
        tmp.write_bytes(b"half")
        corrupt = meta_dir / ("0" * 40 + ".torrent")
        corrupt.write_bytes(b"junk")
        self.entry("other", 1000, 10)
        prune_cache(self.cache, 10**9)
        self.assertTrue(meta.exists() and tmp.exists())  # too recent
        for p in (meta, tmp, corrupt):
            age(p, cache.META_GRACE + 10)
        prune_cache(self.cache, 10**9, keep={"something"})
        self.assertEqual(list(meta_dir.iterdir()), [])
        self.assertTrue((self.cache / "other").exists())

    def test_metadata_of_cached_torrent_stays(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv"])
        save_metadata(self.cache, info)
        meta = next((self.cache / METADATA_DIR).iterdir())
        age(meta, cache.META_GRACE + 10)
        self.entry("Show", 1000, 10)
        prune_cache(self.cache, 10**9)
        self.assertTrue(meta.exists())

    def test_empty_clears_everything(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv"])
        save_metadata(self.cache, info)
        self.entry("Show", 1000, 10)
        self.assertEqual(prune_cache(self.cache, 0), 0)
        self.assertEqual(list(self.cache.iterdir()), [])

    def go_entry(self, ago):
        """A Go engine torrent: "<info hash>.go/data" plus its saved .torrent."""
        info, _ = make_torrent(self.dir / "src", ["a.mkv"])
        save_metadata(self.cache, info)
        key = str(info.info_hashes().v1)
        folder = self.cache / f"{key}.go"
        folder.mkdir()
        (folder / "data").write_bytes(os.urandom(100_000))
        age(folder / "data", ago)
        age(folder, ago)
        return folder, self.cache / METADATA_DIR / f"{key}.torrent"

    def test_go_folder_keeps_its_metadata(self):
        folder, meta = self.go_entry(10)
        age(meta, cache.META_GRACE + 10)  # old, but its torrent is cached
        prune_cache(self.cache, 10**9)
        self.assertTrue(meta.exists() and folder.exists())
        prune_cache(self.cache, 0, keep={folder.name})  # a stream plays it
        self.assertTrue(meta.exists() and folder.exists())

    def test_go_folder_and_metadata_go_together(self):
        folder, meta = self.go_entry(500)
        self.entry("other", 100_000, 5)
        prune_cache(self.cache, 150_000)
        self.assertFalse(folder.exists())
        self.assertFalse(meta.exists())  # at once, not after META_GRACE
        self.assertTrue((self.cache / "other").exists())

    def test_part_file_name(self):
        info, _ = make_torrent(self.dir / "src", ["a.mkv"])

        class Handle:
            def info_hashes(self):
                return info.info_hashes()

        self.assertEqual(
            part_file_name(Handle()), f".{info.info_hashes().get_best()}.parts"
        )


if __name__ == "__main__":
    unittest.main()
