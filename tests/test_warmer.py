"""Torrent warm-up races (streaming.warmup.TorrentWarmer), offline.

Torrents have saved metadata, so no peers or network are needed. Guards:
take() while the warm torrent is still being added (it must not be added
after all), discard() while pending, LRU eviction noting the removal so a
stream of it waits (engine._closing), cache_entries() covering pending and
warm torrents (or the cache pruning deletes their .parts file), a torrent
removed behind the warmer's back, turning warm-up off, resume-point priming.
"""

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers
import libtorrent as lt
from helpers.seeder import OFFLINE_SETTINGS, make_offline
from helpers.torrents import make_torrent

from nyaatorrent.streaming import engine, warmup
from nyaatorrent.streaming.cache import METADATA_DIR
from nyaatorrent.streaming.episodes import save_metadata
from nyaatorrent.streaming.warmup import TorrentWarmer


def setUpModule():
    make_offline()


class WarmerRaces(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        self.cache = self.dir / "streams"
        self.cache.mkdir()
        self.session = lt.session(OFFLINE_SETTINGS)
        self.warmer = TorrentWarmer(
            self.session, self.cache, lambda: 64 * 1024, lambda: True
        )
        self.magnets = []
        for i in range(5):
            info, _ = make_torrent(self.dir / f"src{i}", ["01.mkv", "02.mkv"], seed=i)
            save_metadata(self.cache, info)
            key = str(info.info_hashes().v1)
            self.magnets.append(f"magnet:?xt=urn:btih:{key}&dn=Show")

    def tearDown(self):
        self.warmer.close()
        del self.session
        shutil.rmtree(self.dir, ignore_errors=True)

    def wait_idle(self):
        deadline = time.monotonic() + 10
        while self.warmer._pending and time.monotonic() < deadline:
            time.sleep(0.02)

    def gate_removal(self):
        """Hold warmup's wait_until_removed until the returned event is set."""
        gate = threading.Event()
        real = warmup.wait_until_removed
        warmup.wait_until_removed = lambda key: gate.wait(5)
        self.addCleanup(setattr, warmup, "wait_until_removed", real)
        self.addCleanup(gate.set)
        return gate

    def test_added_primed_with_connection_cap(self):
        self.warmer.warm(self.magnets[0], None)
        self.wait_idle()
        handle = self.warmer.take(self.magnets[0])
        self.assertIsNotNone(handle)
        self.assertEqual(handle.get_file_priorities(), [1, 1])  # ep + piece neighbour
        self.assertGreater(handle.max_connections(), warmup.WARM_MAX_CONNECTIONS)

    def test_take_while_pending_is_not_added(self):
        gate = self.gate_removal()
        self.warmer.warm(self.magnets[0], None)
        self.assertIsNone(self.warmer.take(self.magnets[0]))
        gate.set()
        self.wait_idle()
        self.assertEqual(self.session.get_torrents(), [])
        self.assertEqual(self.warmer._taken, set())

    def test_discard_while_pending(self):
        gate = self.gate_removal()
        self.warmer.warm(self.magnets[1], None)
        self.warmer.discard(self.magnets[1])
        gate.set()
        self.wait_idle()
        self.assertEqual(self.session.get_torrents(), [])

    def test_evicts_least_recently_opened_and_notes_removal(self):
        for m in self.magnets[:3]:
            self.warmer.warm(m, None)
            self.wait_idle()
        self.warmer.warm(self.magnets[0], None)  # opened again: most recent
        self.warmer.warm(self.magnets[3], None)
        self.wait_idle()
        keys = set(self.warmer._pool)
        first = warmup.info_hash(self.magnets[1])
        self.assertNotIn(first, keys)
        self.assertIn(warmup.info_hash(self.magnets[0]), keys)
        self.assertIn(first, engine._closing)  # a stream of it would wait
        engine.wait_until_removed(first)
        # And it can be streamed (added) right away
        self.session.add_torrent(engine.stream_params(self.magnets[1], str(self.cache)))

    def test_cache_entries_cover_pending_and_warm(self):
        gate = self.gate_removal()
        self.warmer.warm(self.magnets[2], None)
        key = warmup.info_hash(self.magnets[2])
        self.assertEqual(self.warmer.cache_entries(), {f".{key}.parts", "Show"})
        gate.set()
        self.wait_idle()
        self.assertEqual(self.warmer.cache_entries(), {f".{key}.parts", "Show"})

    def test_removed_behind_our_back_is_added_again(self):
        self.warmer.warm(self.magnets[0], None)
        self.wait_idle()
        handle = self.warmer._pool[warmup.info_hash(self.magnets[0])].handle
        self.session.remove_torrent(handle)
        deadline = time.monotonic() + 5
        while handle.is_valid() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.warmer.maintain()  # drops it
        self.warmer.warm(self.magnets[0], None)
        self.wait_idle()
        new = self.warmer.take(self.magnets[0])
        self.assertIsNotNone(new)
        self.assertTrue(new.is_valid())

    def test_turned_off_drops_all(self):
        self.warmer.warm(self.magnets[0], None)
        self.wait_idle()
        self.warmer._enabled = lambda: False
        self.warmer.maintain()
        self.assertEqual(self.warmer._pool, {})

    def test_resume_point_primed(self):
        info = lt.torrent_info(str(next((self.cache / METADATA_DIR).iterdir())))
        warmup.TAIL_SIZE, tail = 16 * 1024, warmup.TAIL_SIZE
        self.addCleanup(setattr, warmup, "TAIL_SIZE", tail)
        plan_start = self.warmer._plan(info, None)
        plan_mid = self.warmer._plan(info, None, 0.5)
        self.assertNotEqual(plan_start[1], plan_mid[1])
        self.assertEqual(plan_start[1][0], 1)


if __name__ == "__main__":
    unittest.main()
