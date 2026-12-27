"""Quality chips and safety warnings on result cards (backend/release_checks.py,
the app's glue onto the release-picker package; the package tests its own
chip, size-verdict, ranking, anime-name and grouping rules).

Guards:
- parse_release reads anime names with the package's parse_anime: "Gintama -
  3-nen Z-gumi ... - 11" was episode 3 (a number glued to a word by "-" is
  part of the title). A wrong episode count means a wrong size verdict.
- Grouped results (backend/grouping.py): groups by the total seeders their
  header shows, not their best card (SubsPlease's seeders are spread over
  three qualities and it sank below groups with fewer), the Unknown bucket
  last, hidden groups flagged (not dropped), the sort box ordering cards
  only inside a group, the same torrent listed once.
- A show whose title is a red-flag word ("Crack") isn't flagged.
- A flagged release asks before Watch/Download, once a session; a clean one
  never asks (a stray modal would also hang the GUI tests).
- The "Best" sort hides no result (the package drops 0-seeder releases when
  others are seeded) and a warned card never ranks above a clean one.
- Changing the sort moves the shown cards instead of rebuilding them (their
  covers, open details and episode lists stay), and ▲ turns Best around.
- Library keys of base32 magnets are the hex info hash, the same key as the
  hex magnet of the same torrent.
- A card's episode list of a long batch opened at episode 1: watching
  episode 233 of 300, getting to 235 meant scrolling down from the top. The
  list now opens (and reopens) scrolled to the current episode.
"""

import dataclasses
import unittest
from unittest import mock

import helpers  # isolates HOME/TEMP
from helpers.qt import offscreen, qt_app, wait_for
from PySide6.QtWidgets import QComboBox, QLabel, QMessageBox, QVBoxLayout, QWidget
from release_picker import SizeVerdict

from nyaatorrent.backend.grouping import group_results
from nyaatorrent.backend.library import torrent_key
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.release_checks import (
    best_order,
    parse_nyaa_size,
    parse_release,
    safety_check,
    safety_reasons,
)
from nyaatorrent.gui import episode_list
from nyaatorrent.gui.main_window import MainWindow
from nyaatorrent.gui.settings import SORT_BEST, SORT_OPTIONS
from nyaatorrent.gui.widgets import ResultCard
from nyaatorrent.streaming.engine import VideoFile

EPISODE = "[SubsPlease] Sousou no Frieren - 05 (1080p) [A1B2C3D4].mkv"
ANY = object()  # not checked
GINPACHI = "[SubsPlease] Gintama - 3-nen Z-gumi Ginpachi-sensei"


class Parsing(unittest.TestCase):
    def test_anime_names(self):
        # name: (episodes, season, is_pack)
        cases = {
            # "3-nen" is part of the title, not episode 3
            f"{GINPACHI} - 11 (1080p)": ((11,), ANY, False),
            f"{GINPACHI} (01-12) (1080p) [Batch]": (tuple(range(1, 13)), ANY, True),
        }
        for name, expected in cases.items():
            with self.subTest(name):
                info = parse_release(name)
                for want, got in zip(
                    expected, (info.episodes, info.season, info.is_pack), strict=True
                ):
                    if want is not ANY:
                        self.assertEqual(got, want)

    def test_nyaa_sizes(self):
        for text, size in (
            ("1.5 GiB", round(1.5 * 1024**3)),
            ("350 MiB", 350 * 1024**2),
            ("512 Bytes", 512),
            ("", 0),
            ("big", 0),
        ):
            with self.subTest(text):
                self.assertEqual(parse_nyaa_size(text), size)


class Safety(unittest.TestCase):
    def test_size_is_judged_per_episode(self):
        fake = safety_check(EPISODE, "40 MiB")
        self.assertTrue(fake.flagged)
        self.assertIn("About 40 MB per episode", safety_reasons(fake)[0])
        rng = safety_check("[G] Show - 01 ~ 12 [1080p]", "12 GiB")
        self.assertEqual(rng.bytes_per_episode, 1024**3)
        self.assertIs(rng.size, SizeVerdict.OK)
        batch = safety_check("[G] Show Batch [1080p]", "100 MiB")  # count unknown
        self.assertIs(batch.size, SizeVerdict.UNKNOWN)
        self.assertFalse(batch.flagged)

    def test_red_flag_words_but_not_a_show_named_crack(self):
        bad = safety_check("[G] Show - 03 [720p] password.rar.exe", "300 MiB")
        self.assertTrue(bad.suspicious_name)
        self.assertTrue(bad.flagged)
        crack = safety_check("[Asw] Crack Show - 03 [1080p]", "1.2 GiB")
        self.assertFalse(crack.suspicious_name)


def _result(name: str, size: str, seeders: int = 5, n: int = 10) -> SearchResult:
    magnet = f"magnet:?xt=urn:btih:{f'{n:x}' * 40}"
    return SearchResult(
        name=name, category="Anime", size=size, seeders=seeders, leechers=1,
        date="", magnet=magnet, download_url="", url="",
    )  # fmt: skip


class Card(unittest.TestCase):
    def setUp(self):
        qt_app()

    def _texts(self, result):
        card = offscreen(
            ResultCard(result, True, lambda *a: None, lambda *a: None, lambda c: None)
        )
        self.addCleanup(card.deleteLater)
        return [label.text() for label in card.findChildren(QLabel)]

    def test_chips_and_warning_on_the_card(self):
        texts = self._texts(_result("[G] Show - 05 [1080p HEVC]", "40 MiB"))
        self.assertIn("1080p", texts)
        self.assertIn("HEVC", texts)
        self.assertIn("⚠ Likely fake: too small", texts)
        clean = self._texts(_result(EPISODE, "1.4 GiB"))
        self.assertFalse([t for t in clean if t.startswith("⚠")])

    def test_long_episode_list_opens_at_the_current_episode(self):
        result = _result("[G] Gintama (001-300) [Batch]", "200 GiB", n=7)
        episodes = [
            VideoFile(i, f"Gintama/Gintama - {i + 1:03d}.mkv", 300 * 1024**2)
            for i in range(300)
        ]
        # Known episodes: no fetch from Nyaa
        episode_list._cache[torrent_key(result.magnet)] = episodes
        self.addCleanup(episode_list._cache.pop, torrent_key(result.magnet), None)
        progress = {
            "episode": episodes[232].path, "episode_name": episodes[232].name,
            "position": 60_000, "duration": 1_400_000,
        }  # fmt: skip
        cache = helpers.fresh_dir("episode_list")
        noop = lambda *a: None  # noqa: E731
        card = ResultCard(
            result, True, noop, noop, noop, progress=progress, cache_dir=cache
        )
        offscreen(card)
        self.addCleanup(card.deleteLater)
        card.show()
        card.toggle_episodes()
        rows = card._episodes.rows
        viewport = card._episodes.scroll.viewport()

        def in_view(index):
            row = rows.itemAt(index).widget()
            top = row.mapTo(viewport, row.rect().topLeft()).y()
            return top >= 0 and top + row.height() <= viewport.height()

        self.assertTrue(wait_for(lambda: in_view(232), 5))
        self.assertTrue(in_view(234))  # the one they want next
        self.assertFalse(in_view(0))
        self.assertTrue(rows.itemAt(232).widget().property("current"))
        # Scrolled away, closed and reopened: back at their episode
        card._episodes.scroll.verticalScrollBar().setValue(0)
        card.toggle_episodes()
        card.toggle_episodes()
        self.assertTrue(wait_for(lambda: in_view(232), 5))


class Confirm(unittest.TestCase):
    """MainWindow._confirm_risky on a stand-in window (QMessageBox.exec patched)."""

    def setUp(self):
        qt_app()
        self.window = QWidget()
        self.window._risky_ok = set()
        self.addCleanup(self.window.deleteLater)

    def _ask(self, name, size):
        return MainWindow._confirm_risky(self.window, "m", name, size, "Watch")

    def test_clean_release_never_asks(self):
        with mock.patch.object(QMessageBox, "exec", side_effect=AssertionError):
            self.assertTrue(self._ask(EPISODE, "1.4 GiB"))

    def test_cancel_asks_again_anyway_is_remembered(self):
        with mock.patch.object(QMessageBox, "exec") as exec_:  # closed: cancel
            self.assertFalse(self._ask(EPISODE, "40 MiB"))
            self.assertFalse(self._ask(EPISODE, "40 MiB"))
        self.assertEqual(exec_.call_count, 2)

        def press_anyway(box):
            go = next(b for b in box.buttons() if b.text() == "Watch anyway")
            go.click()

        with mock.patch.object(QMessageBox, "exec", press_anyway):
            self.assertTrue(self._ask(EPISODE, "40 MiB"))
        with mock.patch.object(QMessageBox, "exec", side_effect=AssertionError):
            self.assertTrue(self._ask(EPISODE, "40 MiB"))


def _results():
    """Results in Nyaa's order: (results, the fake one, the 0-seeder one)."""
    fhd = _result("[G] Show - 05 (1080p).mkv", "1.4 GiB", seeders=50, n=1)
    hd = _result("[G] Show - 05 (720p).mkv", "700 MiB", seeders=200, n=2)
    fake = _result("[F] Show - 05 (1080p).mkv", "20 MiB", seeders=900, n=4)
    dead = _result("[D] Show - 05 (1080p).mkv", "1.3 GiB", seeders=0, n=5)
    return [dead, fake, hd, fhd], fake, dead


class BestSort(unittest.TestCase):
    def test_flagged_last_nothing_hidden(self):
        results, fake, dead = _results()
        best = best_order(results)
        self.assertCountEqual(best, results)  # the 0-seeder one too
        self.assertIs(best[-1], fake)
        all_dead = [_result(EPISODE, "1.4 GiB", seeders=0, n=i) for i in (1, 2)]
        self.assertCountEqual(best_order(all_dead), all_dead)

    def test_sort_change_moves_the_shown_cards(self):
        """MainWindow._reorder_results on a stand-in window with real cards."""
        qt_app()
        window = QWidget()
        self.addCleanup(window.deleteLater)
        window.sort_box = QComboBox(window)
        window.sort_box.addItems(SORT_OPTIONS)
        window.sort_ascending = False
        window._sections = []  # flat list (no groups)
        window.results_layout = layout = QVBoxLayout(window)
        layout.addStretch()
        window._sorted_results = lambda r: MainWindow._sorted_results(window, r)
        window._render_results = mock.Mock()
        results, _fake, _dead = _results()
        window._last_results = results
        window._result_cards = []
        for result in results:
            card = ResultCard(
                result, True, lambda *a: None, lambda *a: None, lambda c: None
            )
            window._result_cards.append(card)
            layout.insertWidget(layout.count() - 1, card)
        cards = set(window._result_cards)

        def shown():
            widgets = [layout.itemAt(i).widget() for i in range(layout.count() - 1)]
            self.assertEqual(widgets, window._result_cards)
            return [card.result for card in widgets]

        window.sort_box.setCurrentText(SORT_BEST)
        MainWindow._reorder_results(window)
        self.assertEqual(shown(), best_order(results))
        window.sort_ascending = True  # ▲ turns Best around
        MainWindow._reorder_results(window)
        self.assertEqual(shown(), best_order(results)[::-1])
        self.assertEqual(set(window._result_cards), cards)
        window._render_results.assert_not_called()


class Grouping(unittest.TestCase):
    def test_order_hidden_sort_and_duplicates(self):
        sp_fhd = _result("[SubsPlease] Show - 05 (1080p).mkv", "1.4 GiB", 100, n=1)
        sp_hd = _result("[SubsPlease] Show - 05 (720p).mkv", "700 MiB", 300, n=2)
        sp_06 = _result("[SubsPlease] Show - 06 (1080p).mkv", "1.4 GiB", 40, n=3)
        erai = _result("[Erai-raws] Show - 05 [1080p]", "1.3 GiB", 200, n=4)
        judas = _result("[Judas] Show - 05 [1080p]", "1.2 GiB", 350, n=6)
        loose = _result("Show 05 1080p WEB", "1.2 GiB", 900, n=5)  # no group
        dup = dataclasses.replace(erai)  # the same torrent listed twice
        nyaa = [loose, sp_06, erai, judas, sp_fhd, dup, sp_hd]

        groups = group_results(nyaa, hidden={"erairaws"})
        # SubsPlease (440 in all) before Judas, whose one card (350) beats
        # SubsPlease's best (300). The most seeded name has no group: Unknown
        # still comes last
        self.assertEqual(
            [(g.name, g.hidden) for g in groups],
            [
                ("SubsPlease", False),
                ("Judas", False),
                ("Erai-raws", True),
                ("Unknown", False),
            ],
        )
        self.assertEqual(
            [c.members for c in groups[0].cards], [(sp_hd, sp_fhd), (sp_06,)]
        )
        self.assertEqual(groups[2].files, 1)
        # The sort box (here Nyaa's order) orders cards inside each group only
        by_nyaa = group_results(nyaa, order=nyaa)
        self.assertEqual([g.key for g in by_nyaa], [g.key for g in groups])
        self.assertEqual(
            [c.members for c in by_nyaa[0].cards], [(sp_06,), (sp_hd, sp_fhd)]
        )
        reverse = group_results(nyaa, reverse=True)  # Seeders ▲
        self.assertEqual(reverse[0].cards, groups[0].cards[::-1])


class TorrentKey(unittest.TestCase):
    def test_hex_and_base32_magnets_share_a_key(self):
        hex_hash = "0123456789abcdef0123456789abcdef01234567"
        b32 = "AERUKZ4JVPG66AJDIVTYTK6N54ASGRLH"  # the same 20 bytes
        for magnet, key in (
            (f"magnet:?xt=urn:btih:{hex_hash.upper()}", hex_hash),
            (f"magnet:?xt=urn:btih:{b32}&dn=x", hex_hash),
            ("not a magnet", "not a magnet"),
        ):
            with self.subTest(magnet):
                self.assertEqual(torrent_key(magnet), key)


if __name__ == "__main__":
    unittest.main()
