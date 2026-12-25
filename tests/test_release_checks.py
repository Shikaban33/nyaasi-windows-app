"""Quality chips and safety warnings on result cards (backend/release_checks.py,
on the release-picker package).

Guards:
- Anime names the package alone doesn't read: "Show - 05", "Show S2 - 05"
  (the package takes "S2 - 05" as seasons 2-5), "[05]", "01 ~ 12", "Batch".
  A wrong episode count means a wrong size verdict.
- A show whose title is a red-flag word ("Crack") isn't flagged.
- A flagged release asks before Watch/Download, once a session; a clean one
  never asks (a stray modal would also hang the GUI tests).
"""

import unittest
from unittest import mock

import helpers  # noqa: F401  (isolates HOME/TEMP)
from helpers.qt import offscreen, qt_app
from PySide6.QtWidgets import QLabel, QMessageBox, QWidget
from release_picker import Resolution, SizeVerdict

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.release_checks import (
    episodes_in_release,
    parse_nyaa_size,
    parse_release,
    quality_chips,
    safety_badges,
    safety_check,
    safety_reasons,
)
from nyaatorrent.gui.main_window import MainWindow
from nyaatorrent.gui.widgets import ResultCard

EPISODE = "[SubsPlease] Sousou no Frieren - 05 (1080p) [A1B2C3D4].mkv"


class Parsing(unittest.TestCase):
    def test_anime_episode_forms(self):
        cases = {
            EPISODE: ((5,), None, False),
            "[Group] Show - 05v2 [720p]": ((5,), None, False),
            "[Erai-raws] Show S2 - 05 [1080p]": ((5,), 2, False),
            "[Group] Show [05][1080p]": ((5,), None, False),
            "[Group] Show - 01 ~ 12 [BD 1080p]": (tuple(range(1, 13)), None, True),
            "[Group] Show [01-24][BD]": (tuple(range(1, 25)), None, True),
            "[Group]_Show_-_07_[480p]": ((7,), None, False),
            "Show S01E05 1080p WEB": ((5,), 1, False),
        }
        for name, (episodes, season, pack) in cases.items():
            with self.subTest(name):
                info = parse_release(name)
                self.assertEqual(info.episodes, episodes)
                self.assertEqual(info.season, season)
                self.assertEqual(info.is_pack, pack)

    def test_a_year_is_not_an_episode(self):
        self.assertEqual(parse_release("Show Movie - 2019 (2019) [1080p]").episodes, ())

    def test_batch_word_makes_a_pack_of_unknown_size(self):
        info = parse_release("[Group] Show Batch [1080p]")
        self.assertTrue(info.is_pack)
        self.assertIsNone(episodes_in_release(info))
        self.assertIsNone(episodes_in_release(parse_release("[G] Show - 03 Batch")))
        self.assertEqual(episodes_in_release(parse_release(EPISODE)), 1)

    def test_nyaa_sizes(self):
        self.assertEqual(parse_nyaa_size("1.5 GiB"), round(1.5 * 1024**3))
        self.assertEqual(parse_nyaa_size("350 MiB"), 350 * 1024**2)
        self.assertEqual(parse_nyaa_size("512 Bytes"), 512)
        self.assertEqual(parse_nyaa_size(""), 0)
        self.assertEqual(parse_nyaa_size("big"), 0)


class Chips(unittest.TestCase):
    def test_only_what_the_name_says(self):
        info = parse_release("[G] Show - 01 [BD 1080p HEVC 10bit FLAC]")
        self.assertEqual(quality_chips(info), ["1080p", "HEVC", "10-bit", "FLAC"])
        self.assertEqual(quality_chips(parse_release("[G] Show - 01")), [])


class Safety(unittest.TestCase):
    def test_a_normal_episode_is_fine(self):
        check = safety_check(EPISODE, "1.4 GiB")
        self.assertIs(check.size, SizeVerdict.OK)
        self.assertFalse(check.flagged)
        self.assertEqual(safety_badges(check), [])
        self.assertEqual(safety_reasons(check), [])

    def test_a_tiny_episode_is_likely_fake(self):
        check = safety_check(EPISODE, "40 MiB")
        self.assertIs(check.size, SizeVerdict.FAKE)
        self.assertIs(check.resolution, Resolution.FHD)
        self.assertTrue(check.flagged)
        self.assertEqual(safety_badges(check), [("Likely fake: too small", True)])
        self.assertIn("About 40 MB per episode", safety_reasons(check)[0])

    def test_size_is_judged_per_episode_of_a_range(self):
        name = "[G] Show - 01 ~ 12 [1080p]"
        self.assertEqual(safety_check(name, "12 GiB").bytes_per_episode, 1024**3)
        self.assertIs(safety_check(name, "12 GiB").size, SizeVerdict.OK)

    def test_unknown_episode_count_is_not_judged(self):
        check = safety_check("[G] Show Batch [1080p]", "100 MiB")
        self.assertIs(check.size, SizeVerdict.UNKNOWN)
        self.assertFalse(check.flagged)

    def test_red_flag_words(self):
        check = safety_check("[G] Show - 03 [720p] password.rar.exe", "300 MiB")
        self.assertTrue(check.suspicious_name)
        self.assertEqual(safety_badges(check)[0], ("Suspicious name", True))

    def test_a_show_named_crack_is_not_flagged(self):
        self.assertFalse(
            safety_check("[Asw] Crack Show - 03 [1080p]", "1.2 GiB").suspicious_name
        )


def _result(name: str, size: str) -> SearchResult:
    return SearchResult(
        name=name, category="Anime", size=size, seeders=5, leechers=1,
        date="", magnet=f"magnet:?xt=urn:btih:{'a' * 40}", download_url="", url="",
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

    def test_clean_card_has_no_warning(self):
        texts = self._texts(_result(EPISODE, "1.4 GiB"))
        self.assertFalse([t for t in texts if t.startswith("⚠")])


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

    def test_cancel_stops_and_asks_again(self):
        with mock.patch.object(QMessageBox, "exec") as exec_:
            self.assertFalse(self._ask(EPISODE, "40 MiB"))
            self.assertFalse(self._ask(EPISODE, "40 MiB"))
        self.assertEqual(exec_.call_count, 2)

    def test_anyway_is_remembered_for_the_session(self):
        def press_anyway(box):
            go = next(b for b in box.buttons() if b.text() == "Watch anyway")
            go.click()

        with mock.patch.object(QMessageBox, "exec", press_anyway):
            self.assertTrue(self._ask(EPISODE, "40 MiB"))
        with mock.patch.object(QMessageBox, "exec", side_effect=AssertionError):
            self.assertTrue(self._ask(EPISODE, "40 MiB"))


if __name__ == "__main__":
    unittest.main()
