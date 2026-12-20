"""Real nyaa.si and a real swarm (NYAATORRENT_NETWORK=1; keep requests few).

One search (trusted English-translated anime, "batch", most seeded first),
the episode list from Nyaa's .torrent, and the first bytes streamed from the
real swarm. Guards: search parsing and the .torrent fetch (episodes listed
before any peer sends metadata), and a stream that never starts ("0 peers")
on a well-seeded torrent.
"""

import time
import unittest

import helpers
from helpers.seeder import leech_session

from nyaatorrent.streaming.engine import StreamSession
from nyaatorrent.streaming.episodes import list_episodes, torrent_url

_results = []


def results():
    if not _results:
        from nyaatorrent.backend.search import search

        found = search(1, 2, "batch", 25, filters=2)  # the only search request
        _results.extend(sorted(found, key=lambda r: -r.seeders))
    return _results


@helpers.network
class RealNyaa(unittest.TestCase):
    def test_search_and_episode_list(self):
        res = results()
        self.assertTrue(res, "no search results")
        top = res[0]
        self.assertTrue(top.magnet.startswith("magnet:?"))
        cache = helpers.fresh_dir("net_episodes")
        episodes = list_episodes(top, cache)
        self.assertTrue(episodes, f"no episodes listed for {top.name}")

    def test_stream_first_bytes_from_swarm(self):
        top = next((r for r in results() if r.seeders >= 20), None)
        if top is None:
            self.skipTest("no well-seeded result")
        ses = leech_session(
            listen_interfaces="0.0.0.0:0", enable_dht=True
        )  # a real swarm needs DHT and the public trackers
        out = helpers.fresh_dir("net_stream")
        s = StreamSession(
            ses, top.magnet, str(out), prebuffer=2 * helpers.MB,
            torrent_url=torrent_url(top),
        )  # fmt: skip
        self.addCleanup(s.close)
        deadline = time.monotonic() + 60
        while not s.has_metadata() and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertTrue(s.has_metadata(), "no metadata in 60 s")
        s.select(s.video_files()[0])
        t = time.monotonic()
        while not s.prebuffer_status()[2] and time.monotonic() - t < 120:
            s.check_health()
            time.sleep(0.5)
        print(
            f"\n    {top.name[:60]}: prebuffer {s.prebuffer_status()} after "
            f"{time.monotonic() - t:.1f}s, {s.stats()}"
        )
        self.assertTrue(s.prebuffer_status()[2], f"stuck: {s.problem!r}")
        self.assertTrue(s.read(0, 64 * 1024))


if __name__ == "__main__":
    unittest.main()
