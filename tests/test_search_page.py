"""Search page of the main window (no network: searches are recorded, the
Home page's AniList rows are never loaded).

Guards:
- Clicking a show on the Home page searched for everything: the poster put
  its title in the search box and switched to the Search page, the switch
  moved keyboard focus into the box, and the "back on the page: start a new
  search" clearing emptied it before the search ran. Nyaa then listed all
  anime by seeders. Clearing only follows focus the user gives the box, after
  the page is open.

These tests need the Home page, so setUp writes its own settings: a settings
file left in the test HOME by an earlier module (test_playback's lite mode,
which has no Home page) made the "start fresh" test fail in the slow suite.
"""

import json
import unittest
from unittest import mock

import helpers
from helpers.qt import offscreen, pump, qt_app
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication

from nyaatorrent.gui import home_page, settings
from nyaatorrent.gui.main_window import HOME_PAGE, SEARCH_PAGE, MainWindow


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


if __name__ == "__main__":
    unittest.main()
