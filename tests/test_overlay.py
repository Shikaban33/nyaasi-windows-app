"""Floating overlays over the video (streaming.overlay), off-screen windows.

Guards the deleted-widget overlay crash: the main window outlives the player,
so the subtitle overlay keeps getting its move/resize/minimize events after
the video widget is deleted ("Internal C++ object already deleted"). Also
OsdLabel.show_message over a deleted widget, and detach() twice.
"""

import unittest

import helpers  # noqa: F401
import shiboken6
from helpers.qt import catch_errors, offscreen, pump, qt_app
from PySide6.QtWidgets import QVBoxLayout, QWidget

from nyaatorrent.streaming.overlay import OsdLabel, SubtitleOverlay


class Overlays(unittest.TestCase):
    def setUp(self):
        qt_app()
        self.win = offscreen(QWidget())
        layout = QVBoxLayout(self.win)
        self.video = QWidget()
        layout.addWidget(self.video)
        self.win.show()
        pump(0.1)
        self.addCleanup(self._close)

    def _close(self):
        if shiboken6.isValid(self.win):
            self.win.close()
            self.win.deleteLater()
        pump(0.05)

    def test_subtitles_follow_then_survive_deleted_video(self):
        overlay = SubtitleOverlay(self.win, self.video, {})
        with catch_errors() as errors:
            overlay.set_text("Hello\nworld")
            pump(0.1)
            self.assertTrue(overlay.isVisible())
            shiboken6.delete(self.video)  # the player went away
            self.win.resize(700, 500)
            self.win.move(-4100, -4000)
            self.win.showMinimized()
            pump(0.1)
            self.win.showNormal()
            overlay.set_text("late line")
            overlay.place()
            overlay.detach()
            overlay.detach()
            pump(0.1)
        self.assertEqual(errors, [])
        self.assertFalse(overlay.isVisible())

    def test_detach_then_window_events(self):
        overlay = SubtitleOverlay(self.win, self.video, {})
        overlay.set_text("line")
        pump(0.05)
        with catch_errors() as errors:
            overlay.detach()
            self.video.deleteLater()
            pump(0.05)
            self.win.resize(800, 450)
            pump(0.05)
        self.assertEqual(errors, [])

    def test_osd_over_deleted_widget(self):
        osd = OsdLabel(self.win)
        osd.show_message("Volume 0%", self.video)
        shiboken6.delete(self.video)
        with catch_errors() as errors:
            osd.show_message("Muted", self.video)
            pump(0.05)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
