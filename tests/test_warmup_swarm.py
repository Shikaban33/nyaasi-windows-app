"""Warm-up against a real local swarm (slow: NYAATORRENT_SLOW=1).

A seeder and the warmer's session on 127.0.0.1, files with unaligned sizes.
Guards the .parts rule: nothing of a priority-0 file may reach the disk or
the ".<hash>.parts" file while warming (raising its priority later exports
half-done pieces -> file_too_short -> torrent paused, "0 peers"); taking the
warm torrent and wanting every file must finish without a torrent error; and
cache_entries() must name the folder and the .parts file.
"""

import time
import unittest

import helpers
from helpers import TEST_ROOT
from helpers.seeder import LocalSeeder, leech_session, make_offline

from nyaatorrent.streaming import warmup
from nyaatorrent.streaming.cache import part_file_name
from nyaatorrent.streaming.engine import METADATA_DIR_NAME
from nyaatorrent.streaming.warmup import TorrentWarmer

PIECE = 16 * 1024


@helpers.slow
class WarmSwarm(unittest.TestCase):
    def setUp(self):
        make_offline()
        names = [f"[G] Show - {i:02d}.mkv" for i in range(1, 7)]
        sizes = [(20 + 3 * i) * PIECE + 1000 + 7 * i for i in range(6)]
        files = tuple(zip(names, sizes, strict=True)) + (
            ("Sample.mkv", 21 * PIECE + 5),
            ("a.nfo", 3000),
        )
        self.seeder = LocalSeeder(name="Show", files=files, rate=0, piece=PIECE)
        self.addCleanup(self.seeder.close)
        for attr, value in (("IDLE_SECONDS", 600), ("TAIL_SIZE", 2 * PIECE)):
            self.addCleanup(setattr, warmup, attr, getattr(warmup, attr))
            setattr(warmup, attr, value)

    def run_round(self, mode, prebuffer):
        cache = helpers.fresh_dir(f"swarm-{mode}-{prebuffer}")
        key = self.seeder.info_hash
        if mode == "meta":  # file list known already (Nyaa's .torrent)
            (cache / METADATA_DIR_NAME).mkdir()
            meta = cache / METADATA_DIR_NAME / f"{key}.torrent"
            meta.write_bytes(self.seeder.torrent_bytes)
        leech = leech_session()
        warmer = TorrentWarmer(leech, cache, lambda: prebuffer, lambda: True)
        self.addCleanup(warmer.close)
        magnet = self.seeder.magnet
        warmer.warm(magnet, None)
        handle = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            warmer.maintain()
            time.sleep(0.1)
            with warmer._lock:
                w = warmer._pool.get(key)
            if w is None or not w.primed:
                continue
            handle = w.handle
            pp = handle.get_piece_priorities()
            if (
                handle.status().has_metadata
                and pp
                and all(handle.have_piece(i) for i, p in enumerate(pp) if p)
            ):
                time.sleep(0.5)  # let late blocks land
                break
        self.assertIsNotNone(handle, f"{mode}: never warmed")
        ti = handle.torrent_file()
        fp = handle.get_file_priorities()
        wanted = sum(1 for p in handle.get_piece_priorities() if p)
        self.assertLessEqual(wanted, (prebuffer + warmup.TAIL_SIZE) // PIECE + 4)
        progress = handle.file_progress()
        for i, p in enumerate(fp):
            if p == 0:
                self.assertEqual(
                    progress[i], 0, f"{mode}: priority-0 file {i} has data"
                )
        parts = cache / part_file_name(handle)
        self.assertFalse(
            parts.exists() and parts.stat().st_size, f"{mode}: .parts has data"
        )
        self.assertIn(part_file_name(handle), warmer.cache_entries())
        self.assertIn("Show", warmer.cache_entries())
        taken = warmer.take(magnet)
        self.assertIsNotNone(taken)
        taken.prioritize_files([4] * ti.files().num_files())
        taken.connect_peer(("127.0.0.1", self.seeder.port))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            st = taken.status()
            self.assertEqual(st.errc.value(), 0, f"{mode}: {st.errc.message()}")
            if st.is_seeding:
                break
            time.sleep(0.1)
        self.assertTrue(taken.status().is_seeding, f"{mode}: didn't finish after take")
        for a in leech.pop_alerts():
            name = type(a).__name__
            if "error" in name and not name.startswith(("tracker", "dht", "udp")):
                self.fail(f"{mode}: {name}: {a.message()}")
        leech.remove_torrent(taken)

    def test_magnet_and_saved_metadata(self):
        self.assertTrue(TEST_ROOT.exists())
        for mode in ("magnet", "meta"):
            for prebuffer in (64 * 1024, 128 * 1024):
                with self.subTest(mode=mode, prebuffer=prebuffer):
                    self.run_round(mode, prebuffer)


if __name__ == "__main__":
    unittest.main()
