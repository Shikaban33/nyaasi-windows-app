"""Result-card covers from the shared cache of finished covers (rounded_cover).

Guards: a search with dozens of releases of one show decoded and rounded the
same cover once per card on the GUI thread; now they share one finished
pixmap, and every card still gets its cover. A card deleted while its cover
lookup is still running is never touched (deleted Qt widgets). Bytes that
aren't an image give no cover instead of an error.
No network: covers are PNGs made here, AniList and downloads are mocked.
"""

from __future__ import annotations

import threading
import types
import unittest
from unittest import mock

import helpers  # noqa: F401  (isolates HOME/TEMP)
from helpers.qt import catch_errors, offscreen, pump, qt_app, wait_for
from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QEvent, QIODevice
from PySide6.QtGui import QColor, QImage

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.gui import widgets
from nyaatorrent.gui.anime_details import clear_cover_cache, rounded_cover
from nyaatorrent.gui.widgets import THUMB_H, THUMB_RADIUS, THUMB_W, ResultCard

COVER_URL = "https://img.example/cover.png"


def _png(color: str = "#3070c0", width: int = 120, height: int = 170) -> bytes:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    raw = QByteArray()
    buffer = QBuffer(raw)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(raw.data())


def _result(n: int) -> SearchResult:
    return SearchResult(
        name=f"[Group{n}] Some Show - {n:02d} [1080p]", category="Anime",
        size="1.2 GiB", seeders=5, leechers=1, date="",
        magnet=f"magnet:?xt=urn:btih:{f'{n % 16:x}' * 40}", download_url="", url="",
    )  # fmt: skip


def _card(n: int) -> ResultCard:
    return ResultCard(
        _result(n), True, lambda *a: None, lambda *a: None, lambda c: None,
        details=True,
    )  # fmt: skip


def _drain_cover_jobs() -> None:
    widgets._covers().waitForDone(10_000)
    pump(0.05)


class RoundedCover(unittest.TestCase):
    def test_cover_and_not_an_image(self):
        qt_app()
        clear_cover_cache()
        self.addCleanup(clear_cover_cache)
        cover = rounded_cover(_png(), THUMB_W, THUMB_H, THUMB_RADIUS)
        self.assertEqual(cover.width(), THUMB_W * 2)  # drawn at 2x for high DPI
        for data in (b"", b"<html>"):
            self.assertIsNone(rounded_cover(data, THUMB_W, THUMB_H, THUMB_RADIUS))


class CardsShareCovers(unittest.TestCase):
    def setUp(self):
        qt_app()
        _drain_cover_jobs()  # nothing left from other tests
        clear_cover_cache()
        self.addCleanup(clear_cover_cache)
        info = types.SimpleNamespace(thumb_url=COVER_URL, cover_url="")
        self.info = mock.patch.object(
            widgets, "fetch_anime_info", return_value=info
        ).start()
        mock.patch.object(widgets, "fetch_image", return_value=_png()).start()
        self.addCleanup(mock.patch.stopall)

    def test_many_cards_of_one_show_get_its_cover(self):
        cards = [offscreen(_card(n)) for n in range(25)]
        for card in cards:
            self.addCleanup(card.deleteLater)
        self.assertTrue(
            wait_for(
                lambda: all(not c.thumb.pixmap().isNull() for c in cards), timeout=10
            )
        )

    def test_card_deleted_while_waiting_is_not_touched(self):
        release = threading.Event()
        started = threading.Event()

        def slow_lookup(title):
            started.set()
            release.wait(10)
            return types.SimpleNamespace(thumb_url=COVER_URL, cover_url="")

        self.info.side_effect = slow_lookup
        with catch_errors() as errors:
            waiting = _card(1)
            queued = _card(2)  # behind it in the one-thread pool
            self.assertTrue(started.wait(5))
            waiting.deleteLater()
            queued.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            release.set()
            _drain_cover_jobs()
            survivor = offscreen(_card(3))
            self.addCleanup(survivor.deleteLater)
            self.assertTrue(
                wait_for(lambda: not survivor.thumb.pixmap().isNull(), timeout=10)
            )
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
