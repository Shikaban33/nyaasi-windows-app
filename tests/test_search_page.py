"""Search page of the main window (no network: searches are recorded, the
Home page's AniList rows are never loaded).

Guards:
- Clicking a show on the Home page searched for everything: the poster put
  its title in the search box and switched to the Search page, the switch
  moved keyboard focus into the box, and the "back on the page: start a new
  search" clearing emptied it before the search ran. Nyaa then listed all
  anime by seeders. Clearing only follows focus the user gives the box, after
  the page is open.
- Grouped results: switching a card's quality must switch everything the
  card acts on (Watch, Download and the heart read card.result); the chips
  only show or hide group sections; the Group toggle off gives today's flat
  list.
- A card's stats row wrapped onto a second line in a narrow window and the
  card (fixed at one line's height) cut that line off: a card is as tall as
  its heightForWidth.
- A hidden group stays out of the results (and builds no cards, even one
  the user had opened) across searches, and out of the results count, with
  a "Hidden groups (n)" row to show it and Settings to unhide it; folded
  groups build no cards until opened.

These tests need the Home page, so setUp writes its own settings: a settings
file left in the test HOME by an earlier module (test_playback's lite mode,
which has no Home page) made the "start fresh" test fail in the slow suite.
"""

import json
import unittest
from unittest import mock

import helpers
from helpers.qt import offscreen, pump, qt_app
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.gui import home_page, settings
from nyaatorrent.gui.main_window import (
    HOME_PAGE,
    SEARCH_PAGE,
    SETTINGS_PAGE,
    MainWindow,
)


class SearchFromHome(unittest.TestCase):
    def setUp(self):
        qt_app()
        helpers.check_isolated()
        settings.SETTINGS_FILE.write_text(json.dumps({"lite_mode": False}))
        patch = mock.patch.object(home_page.HomePage, "load_once", lambda self: None)
        patch.start()
        self.addCleanup(patch.stop)
        self.w = offscreen(MainWindow(), 1100, 700)
        self.searches = []
        self.w.tasks.submit_search = lambda *args: self.searches.append(args[3])
        self.w.show()
        self.w.activateWindow()
        pump(0.3)
        self.addCleanup(self._close)

    def _close(self):
        self.w.close()
        pump(0.2)
        self.w.deleteLater()
        pump(0.2)

    def _poster_click(self, title):
        self.w._navigate_to(HOME_PAGE)
        pump(0.1)
        self.w.home_page.search_requested.emit(title)
        pump(0.3)

    def test_poster_searches_its_title(self):
        for title in ("Kusuriya no Hitorigoto", "Tensei Goblin Dakedo Shitsumon Aru"):
            self._poster_click(title)
            self.assertEqual(self.w.stacked.currentIndex(), SEARCH_PAGE)
            self.assertEqual(self.searches[-1], title)
            self.assertEqual(self.w.keyword_entry.text(), title)

    def test_poster_after_an_earlier_search(self):
        # An earlier search left text behind: coming back armed the clearing
        self.w._navigate_to(SEARCH_PAGE)
        self.w.keyword_entry.setText("One Piece")
        self.w._search()
        self.w.keyword_entry.setFocus(Qt.FocusReason.MouseFocusReason)
        self._poster_click("Kusuriya no Hitorigoto")
        self.assertEqual(self.searches[-1], "Kusuriya no Hitorigoto")
        self.assertEqual(self.w.keyword_entry.text(), "Kusuriya no Hitorigoto")

    def test_clicking_the_box_after_coming_back_still_starts_fresh(self):
        self.w._navigate_to(SEARCH_PAGE)
        self.w.keyword_entry.setText("One Piece")
        self.w._search()
        self.w._navigate_to(HOME_PAGE)
        self.w._navigate_to(SEARCH_PAGE)
        pump(0.1)
        self.assertEqual(self.w.keyword_entry.text(), "One Piece")
        # The click's focus event itself: setFocus() only sends one while the
        # test window is the active one, which Windows doesn't always grant
        QApplication.sendEvent(
            self.w.keyword_entry,
            QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason),
        )
        pump(0.1)
        self.assertEqual(self.w.keyword_entry.text(), "")


def _result(name, seeders, n):
    return SearchResult(
        name=name, category="1_2", size=f"{n}00 MiB", seeders=seeders, leechers=1,
        date="", magnet=f"magnet:?xt=urn:btih:{f'{n:x}' * 40}", download_url="",
        url="",
    )  # fmt: skip


def _delete_now():
    """Run the pending deleteLater()s: without app.exec() nothing else does."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class GroupedResults(unittest.TestCase):
    def setUp(self):
        qt_app()
        helpers.check_isolated()
        # Lite mode: no AniList covers or details (no network)
        settings.SETTINGS_FILE.write_text(json.dumps({"lite_mode": True}))
        self.w = offscreen(MainWindow(), 1100, 700)
        self.w.tasks.submit_search = lambda *args: None
        self.w.show()
        pump(0.2)
        self.addCleanup(self._close)
        self.fhd = _result("[SubsPlease] Show - 05 (1080p) [AB12CD34].mkv", 100, 1)
        self.hd = _result("[SubsPlease] Show - 05 (720p) [EF56AB78].mkv", 300, 2)
        self.erai = _result("[Erai-raws] Show - 05 [1080p]", 50, 3)
        self.loose = _result("Show 05 1080p WEB", 20, 4)
        self.w.library.add_favorite(self.fhd)  # shown first: it is a favorite
        self.w._show_results([self.loose, self.erai, self.fhd, self.hd])
        pump(0.1)

    def _close(self):
        self.w.close()
        pump(0.2)
        self.w.deleteLater()
        pump(0.2)

    def test_quality_switch_chips_and_flat_list(self):
        w = self.w
        sections = {s.key: s for s in w._sections}
        card = sections["subsplease"].cards[0]
        self.assertIs(card.result, self.fhd)
        self.assertTrue(card.is_favorite)
        pill = next(
            b for b in card.findChildren(QPushButton) if b.objectName() == "segBtn"
            and b.text() == "720p"
        )  # fmt: skip
        pill.click()
        _delete_now()  # the old variant's badges
        self.assertIs(card.result, self.hd)
        self.assertFalse(card.is_favorite)
        texts = [label.text() for label in card.findChildren(QLabel)]
        self.assertIn("300 seeders", texts)
        self.assertNotIn("100 seeders", texts)

        chip = next(
            b for b in w.group_chips.findChildren(QPushButton)
            if b.text().startswith("Erai-raws")
        )  # fmt: skip
        chip.click()
        self.assertEqual(
            {k for k, s in sections.items() if not s.isHidden()}, {"erairaws"}
        )
        self.assertEqual(w._sections, list(sections.values()))  # not rebuilt

        w.group_btn.setChecked(False)
        self.assertEqual(w._sections, [])
        self.assertTrue(w.group_chips.isHidden())
        self.assertEqual(
            [c.result for c in w._result_cards],
            [self.loose, self.erai, self.fhd, self.hd],  # Nyaa's order
        )

    def test_wrapped_stats_row_is_not_clipped(self):
        w = self.w
        tags = "[HEVC 10bit x265][AAC][Dual Audio][Multiple Subtitle][BD]"
        long = [
            _result(f"[Erai-raws] A Long Show - 01 [{q}]{tags}", 100 * n, n)
            for n, q in enumerate(("1080p", "720p", "480p"), 5)
        ]
        w._show_results([*long, self.loose])
        for width in (1300, 1000):  # 1000: the window's narrowest
            w.resize(width, 700)
            pump(0.3)
            wide, plain = (s.cards[0] for s in w._sections)
            with self.subTest(width=width):
                for card in (wide, plain):
                    self.assertEqual(card.height(), card.heightForWidth(card.width()))
                lowest = max(
                    label.mapTo(wide, label.rect().bottomLeft()).y()
                    for label in wide.findChildren(QLabel)
                    if label.isVisible()
                )
                self.assertLess(lowest, wide.height())
        self.assertGreater(wide.height(), plain.height())  # it did wrap

    def test_hidden_and_folded_groups(self):
        w = self.w
        results = [self.erai] + [
            _result(f"[Group{n}] Show - {n:02d} [1080p]", n, n) for n in range(5, 25)
        ]
        w._show_results(results)
        last = w._sections[-1]
        self.assertFalse(last.is_open)  # the top groups open, the rest wait
        self.assertEqual(last.cards, [])
        last.toggle()
        self.assertEqual(len(last.cards), 1)

        erai = next(s for s in w._sections if s.key == "erairaws")
        erai.toggle()
        erai.toggle()  # the user opened it (remembered), then hides it
        # What "Hide this group" (a chip's or a header's right-click) emits
        w.group_chips.hide_requested.emit("erairaws", "Erai-raws")
        saved = json.loads(settings.SETTINGS_FILE.read_text())
        self.assertEqual(saved["hidden_groups"], {"erairaws": "Erai-raws"})
        w._show_results(list(results))  # the next search: still hidden
        _delete_now()
        erai = next(s for s in w._sections if s.key == "erairaws")
        self.assertTrue(erai.isHidden())
        self.assertEqual(erai.cards, [])  # folded while hidden, though opened
        self.assertTrue(w.results_count.text().startswith("20 results"))
        row = w._hidden_row
        self.assertFalse(row.isHidden())
        self.assertEqual(row.text(), "Hidden groups (1) – show")
        row.click()
        self.assertFalse(erai.isHidden())
        self.assertTrue(row.isHidden())
        self.assertTrue(w.results_count.text().startswith("21 results"))

        w._navigate_to(SETTINGS_PAGE)
        _delete_now()
        unhide = [b for b in w.findChildren(QPushButton) if b.text() == "Unhide"]
        self.assertEqual(len(unhide), 1)
        unhide[0].click()
        saved = json.loads(settings.SETTINGS_FILE.read_text())
        self.assertEqual(saved["hidden_groups"], {})
        w._show_results(list(results))
        self.assertTrue(w._hidden_row.isHidden())
        self.assertFalse(any(s.isHidden() for s in w._sections))


if __name__ == "__main__":
    unittest.main()
