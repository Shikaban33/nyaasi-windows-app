"""Favorites saved as JSON and loaded back as SearchResults.

Guards: SearchResult moved from a pydantic model to a dataclass, so loading
must filter the saved keys itself. A favorites file with the "added"
timestamp, an unknown key (from an older or newer version) or a broken entry
must still load, without crashing the Library page. Uses the isolated HOME.
"""

from __future__ import annotations

import json
import time
import unittest

import helpers  # noqa: F401  (isolates HOME/TEMP)

from nyaatorrent.backend import library as library_module
from nyaatorrent.backend.library import Library
from nyaatorrent.backend.models import SearchResult


def _result(n: int, **extra) -> SearchResult:
    return SearchResult(
        name=f"[G] Show {n} - 01 [1080p]", category="1_2", size="1.2 GiB",
        seeders=7, leechers=2, date="Fri, 25 Dec 2026 10:00:00 -0000",
        magnet=f"magnet:?xt=urn:btih:{f'{n:x}' * 40}&dn=x",
        download_url=f"https://nyaa.si/download/{n}.torrent",
        url=f"https://nyaa.si/view/{n}", **extra,
    )  # fmt: skip


class Favorites(unittest.TestCase):
    def setUp(self):
        self.file = library_module.FAVORITES_FILE
        self.history = library_module.WATCH_HISTORY_FILE
        for path in (self.file, self.history):
            path.unlink(missing_ok=True)
            self.addCleanup(path.unlink, missing_ok=True)

    def test_round_trip(self):
        lib = Library()
        first = _result(1, trusted=True)
        second = _result(2, remake=True)
        lib.add_favorite(first)
        time.sleep(0.05)  # coarse Windows clock: distinct "added"
        lib.add_favorite(second)
        self.assertTrue(lib.is_favorite(first.magnet))

        saved = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 2)
        self.assertTrue(all("added" in entry for entry in saved.values()))

        loaded = Library().favorites()
        self.assertEqual(loaded, [second, first])  # newest first
        self.assertIsInstance(loaded[0], SearchResult)

        lib.remove_favorite(first.magnet)
        self.assertEqual(Library().favorites(), [second])

    def test_old_and_unknown_keys(self):
        good = _result(3)
        entry = {
            "name": good.name,
            "category": good.category,
            "size": good.size,
            "seeders": good.seeders,
            "leechers": good.leechers,
            "date": good.date,
            "magnet": good.magnet,
            "download_url": good.download_url,
            "url": good.url,
            "added": 1_700_000_000.0,
            "uploader": "someone",
            "id": "3",
        }  # no trusted/remake: an older file
        broken = {"name": "missing fields", "added": 1.0}
        self.file.write_text(
            json.dumps({"3" * 40: entry, "f" * 40: broken}), encoding="utf-8"
        )
        loaded = Library().favorites()
        self.assertEqual(loaded, [good])
        self.assertFalse(loaded[0].trusted)


if __name__ == "__main__":
    unittest.main()
