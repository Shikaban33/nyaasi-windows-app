"""Fullscreen video fills the window edge to edge on black (off-screen, no
playback, Qt engine).

Guards the "lines around the video in fullscreen" bug: the painted sky
(SkyBackground) showed as light lines wherever the native video window didn't
quite reach the window's edges (size rounding at fractional scales), and
Windows 11 drew its 1 px window border around the fullscreen window. Now the
sky paints black and the PlayerView paints black behind the video while
fullscreen, the Windows border is turned off, and leaving fullscreen restores
the windowed look (sky, margins, sidebar, header, controls).

The window's own showFullScreen() is replaced (no real fullscreen window
takes over the screen) and the fullscreen controls bar is placed off-screen.
"""

import unittest

import helpers  # noqa: F401
from helpers.qt import catch_errors, muted_players, offscreen, pump, qt_app
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor, QPixmap, QRegion
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.gui.main_window import CONTENT_MARGINS, MainWindow
from nyaatorrent.gui.settings import DEFAULT_SETTINGS, PLAYER_QT
from nyaatorrent.gui.styles import SkyBackground
from nyaatorrent.streaming.player import PLAYER_PAGE, PlayerView
from nyaatorrent.streaming.server import StreamServer

BLACK = QColor("black").rgb()


class _Stream:
    """What PlayerView needs of a stream to sit on its player page idle."""

    is_local = True  # no status thread
    info_hash = "c" * 40
    shared = False
    file = None
    closed = False

    def has_metadata(self):
        return False

    def video_files(self):
        return []

    def prebuffer_status(self):
        return 0, 1, False

    def stats(self):
        return {"speed_mb": 0.0, "peers": 0, "seeds": 0, "downloaded_pct": 0.0}

    def close(self, delete_files=True):
        self.closed = True


class _Host(QMainWindow):
    """MainWindow's layout around the player (sky, sidebar, content margins,
    page stack) with its real fullscreen handler, without its services."""

    _on_player_fullscreen = MainWindow._on_player_fullscreen

    def __init__(self):
        super().__init__()
        self.sky = SkyBackground(True)
        self.setCentralWidget(self.sky)
        layout = QHBoxLayout(self.sky)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(200)
        layout.addWidget(self.sidebar)
        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(*CONTENT_MARGINS)
        self.content_layout.setSpacing(16)
        self.stacked = QStackedWidget()
        self.player_page = QWidget()
        self.player_layout = QVBoxLayout(self.player_page)
        self.player_layout.setContentsMargins(0, 0, 0, 0)
        self.stacked.addWidget(self.player_page)
        self.content_layout.addWidget(self.stacked)
        layout.addWidget(content, stretch=1)
        self.shown_as: list[str] = []

    # Recorded instead of done: a real fullscreen window would cover the screen
    def showFullScreen(self):  # noqa: N802
        self.shown_as.append("fullscreen")

    def showMaximized(self):  # noqa: N802
        self.shown_as.append("maximized")

    def showNormal(self):  # noqa: N802
        self.shown_as.append("normal")


def _pixel(widget: QWidget, x: int, y: int, children: bool = True) -> int:
    """The color `widget` paints at (x, y); only its own paintEvent when
    `children` is False."""
    pixmap = QPixmap(widget.size())
    pixmap.fill(QColor("magenta"))
    flags = QWidget.RenderFlag.DrawWindowBackground
    if children:
        flags |= QWidget.RenderFlag.DrawChildren
    widget.render(pixmap, QPoint(), QRegion(), flags)
    return pixmap.toImage().pixel(x, y)


class FullscreenEdgeToEdge(unittest.TestCase):
    def setUp(self):
        qt_app()
        self.enterContext(muted_players())
        self.errors = self.enterContext(catch_errors())
        self.server = StreamServer()
        self.addCleanup(self.server.shutdown)
        self.host = offscreen(_Host(), 1100, 700)
        self.view = PlayerView(
            _Stream(),
            self.server,
            "Test",
            settings=dict(DEFAULT_SETTINGS, video_player=PLAYER_QT),
        )
        self.view._timer.stop()  # no polling of the fake stream
        self.view.fullscreen_changed.connect(self.host._on_player_fullscreen)
        self.host.player_layout.addWidget(self.view)
        self.view.pages.setCurrentIndex(PLAYER_PAGE)
        # The fullscreen controls bar goes off-screen, not onto the real screen
        bar = self.view._fullscreen_bar
        start = bar.start
        bar.start = lambda content, _screen, cursor_widgets: start(
            content, QRect(-4000, -4000, 1100, 700), cursor_widgets
        )
        self.host.show()
        pump(0.2)
        self.addCleanup(self._close)

    def _close(self):
        self.view.stop()
        self.host.close()
        self.host.deleteLater()
        pump(0.1)

    def _video_rect(self) -> QRect:
        video = self.view.video
        return QRect(video.mapTo(self.host.sky, QPoint(0, 0)), video.size())

    def test_fullscreen_fills_on_black_and_restores(self):
        host, view = self.host, self.view
        windowed = self._video_rect()
        self.assertNotEqual(windowed, host.sky.rect())  # margins, sidebar, header
        sky_pixel = _pixel(host.sky, 2, 2, children=False)
        self.assertNotEqual(sky_pixel, BLACK)

        view._set_fullscreen(True)
        pump(0.2)
        self.assertEqual(host.shown_as, ["fullscreen"])
        self.assertTrue(host.sidebar.isHidden())
        self.assertTrue(view.header_widget.isHidden())
        self.assertTrue(view.status_label.isHidden())
        self.assertEqual(host.content_layout.contentsMargins().left(), 0)
        self.assertEqual(host.content_layout.contentsMargins().top(), 0)
        self.assertEqual(host.content_layout.contentsMargins().right(), 0)
        self.assertEqual(host.content_layout.contentsMargins().bottom(), 0)
        # The video covers the whole window: no edge of sky or page around it
        self.assertEqual(self._video_rect(), host.sky.rect())
        # And whatever it might leave uncovered is black, not sky
        self.assertTrue(host.sky.blackout())
        sky = host.sky
        for x, y in ((0, 0), (sky.width() - 1, sky.height() - 1)):
            self.assertEqual(_pixel(sky, x, y, children=False), BLACK)
        self.assertEqual(_pixel(view, 0, 0, children=False), BLACK)
        self.assertEqual(
            _pixel(view, view.width() - 1, view.height() - 1, children=False), BLACK
        )

        view._set_fullscreen(False)
        pump(0.2)
        self.assertEqual(host.shown_as, ["fullscreen", "normal"])
        self.assertFalse(host.sky.blackout())
        self.assertEqual(_pixel(host.sky, 2, 2, children=False), sky_pixel)
        self.assertFalse(host.sidebar.isHidden())
        self.assertFalse(view.header_widget.isHidden())
        self.assertEqual(
            host.content_layout.contentsMargins().left(), CONTENT_MARGINS[0]
        )
        self.assertIs(view.controls_bar.parentWidget(), view.video.parentWidget())
        self.assertEqual(self._video_rect(), windowed)
        self.assertNotEqual(_pixel(view, 0, 0, children=False), BLACK)
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_stop_while_fullscreen_restores(self):
        self.view._set_fullscreen(True)
        pump(0.1)
        self.view.stop()
        pump(0.1)
        self.assertFalse(self.host.sky.blackout())
        self.assertFalse(self.host.sidebar.isHidden())
        self.assertEqual(self.host.shown_as, ["fullscreen", "normal"])
        self.assertEqual(self.errors, [], "\n".join(self.errors))


if __name__ == "__main__":
    unittest.main()
