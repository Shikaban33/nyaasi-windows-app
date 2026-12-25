"""When the player starts downloading the next episode
(streaming.player.PlayerView._preload_next), no playback.

Guards: the owner wants the next episode preloaded 5 minutes before the end of
the current one (it was 3); earlier wastes data on episodes nobody watches,
later can stall the start of the next one.
"""

import unittest
from types import SimpleNamespace

import helpers  # noqa: F401  (isolates HOME/TEMP)

from nyaatorrent.streaming import player

MIN = 60_000
EPISODE = 24 * MIN


def view(position_ms, next_index=1, already=None, duration=EPISODE):
    """Just what _preload_next reads of a PlayerView."""
    poller = SimpleNamespace(prefetch=already)
    stub = SimpleNamespace(
        _poller=poller,
        player=SimpleNamespace(duration=lambda: duration),
        _next_index=lambda: next_index,
        episode_box=SimpleNamespace(itemData=lambda i: f"episode {i + 1}"),
    )
    player.PlayerView._preload_next(stub, position_ms)
    return poller.prefetch


class PreloadNext(unittest.TestCase):
    def test_five_minutes_before_the_end(self):
        self.assertEqual(player.PRELOAD_BEFORE_END_MS, 5 * MIN)
        self.assertIsNone(view(EPISODE - 5 * MIN - 1000))  # 5:01 left: not yet
        self.assertEqual(view(EPISODE - 5 * MIN), "episode 2")
        self.assertEqual(view(EPISODE - 2 * MIN), "episode 2")

    def test_nothing_to_preload(self):
        self.assertIsNone(view(EPISODE - MIN, next_index=None))  # last episode
        self.assertIsNone(view(EPISODE - MIN, duration=0))  # length unknown yet
        self.assertEqual(view(EPISODE - MIN, already="episode 2"), "episode 2")

    def test_downloaded_files_dont_preload(self):
        stub = SimpleNamespace(_poller=None)  # local files have no poller
        player.PlayerView._preload_next(stub, EPISODE - MIN)  # no error


if __name__ == "__main__":
    unittest.main()
