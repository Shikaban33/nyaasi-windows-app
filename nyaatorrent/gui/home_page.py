"""The home page: side-scrolling rows of anime posters from AniList
(trending, this season, ongoing...). Clicking a poster searches nyaa for it."""

from __future__ import annotations

import datetime

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QPropertyAnimation,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.anime_info import (
    HomeEntry,
    RateLimitedError,
    fetch_home_sections,
    fetch_image,
    search_term,
    season_of,
)
from nyaatorrent.gui.anime_details import rounded_cover

POSTER_W, POSTER_H = 150, 212
POSTER_RADIUS = 14
POSTER_SPACING = 14
SCROLL_ANIMATION_MS = 380
IMAGE_THREADS = 6

LOADING, CONTENT, MESSAGE = 0, 1, 2


class _Signals(QObject):
    sections = Signal(object, str)  # [(heading, [HomeEntry])], error message
    image = Signal(str, bytes)  # url, image data


class _SectionsJob(QRunnable):
    def __init__(self, signals: _Signals) -> None:
        super().__init__()
        self._signals = signals

    def run(self) -> None:
        sections, error = [], ""
        try:
            sections = fetch_home_sections()
        except RateLimitedError as exc:
            error = str(exc)
        except OSError as exc:
            error = f"Couldn't reach AniList: {exc}"
        except (ValueError, KeyError) as exc:
            error = f"Unexpected answer from AniList: {exc}"
        try:
            self._signals.sections.emit(sections, error)
        except RuntimeError:
            pass  # the app is closing


class _ImageJob(QRunnable):
    def __init__(self, url: str, signals: _Signals) -> None:
        super().__init__()
        self._url = url
        self._signals = signals

    def run(self) -> None:
        try:
            data = fetch_image(self._url)
        except (OSError, ValueError):
            return  # the poster keeps its placeholder
        try:
            self._signals.image.emit(self._url, data)
        except RuntimeError:
            pass


def _greeting(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 18:
        return "Good afternoon"
    return "Good evening"


def _caption(entry: HomeEntry) -> str:
    """Small line under the title, e.g. "Ep 7 in 2d · 84%"."""
    parts = []
    if entry.next_episode and entry.next_episode_in is not None:
        days, rest = divmod(entry.next_episode_in, 86400)
        wait = f"{days}d" if days else f"{max(1, rest // 3600)}h"
        parts.append(f"Ep {entry.next_episode} in {wait}")
    elif entry.format:
        parts.append(entry.format)
    if entry.score:
        parts.append(f"{entry.score}%")
    return "  ·  ".join(parts)


class PosterCard(QFrame):
    clicked = Signal(str)  # the search term

    def __init__(self, entry: HomeEntry) -> None:
        super().__init__()
        self.entry = entry
        self.term = search_term(entry.title, entry.english)
        self.setObjectName("poster")
        self.setFixedWidth(POSTER_W)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        names = entry.title + (f"\n{entry.english}" if entry.english else "")
        self.setToolTip(f"{names}\n\nClick to search for “{self.term}”")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.cover = QLabel()
        self.cover.setObjectName("posterCover")
        self.cover.setFixedSize(POSTER_W, POSTER_H)
        layout.addWidget(self.cover)

        title = QLabel(entry.title)
        title.setObjectName("posterTitle")
        title.setWordWrap(True)
        title.setFixedHeight(36)  # two lines
        title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(title)
        caption = QLabel(_caption(entry))
        caption.setObjectName("posterCaption")
        layout.addWidget(caption)

    def set_cover(self, data: bytes) -> None:
        pixmap = rounded_cover(data, POSTER_W, POSTER_H, POSTER_RADIUS)
        if pixmap is not None:
            self.cover.setPixmap(pixmap)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit(self.term)
        super().mouseReleaseEvent(event)


class _SidewaysScrollArea(QScrollArea):
    """Scrolls only sideways; up/down wheel turns go to the page around it."""

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta()
        if abs(delta.y()) > abs(delta.x()):
            outer = self._outer_scroll_area()
            if outer is not None:
                QApplication.sendEvent(outer.viewport(), event.clone())
            event.accept()
            return
        super().wheelEvent(event)

    def _outer_scroll_area(self) -> QAbstractScrollArea | None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                return parent
            parent = parent.parentWidget()
        return None


class PosterRow(QWidget):
    """A heading with ‹ › buttons above a horizontally scrolling poster strip."""

    def __init__(self, heading: str, posters: list[PosterCard]) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel(heading)
        title.setObjectName("sectionTitle")
        header.addWidget(title)
        header.addStretch()
        for text, direction in (("‹", -1), ("›", 1)):
            btn = QPushButton(text)
            btn.setObjectName("roundArrow")
            btn.setFixedSize(32, 32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, d=direction: self.scroll_by_page(d))
            header.addWidget(btn)
        layout.addLayout(header)

        strip = QWidget()
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(0, 0, 0, 0)
        strip_layout.setSpacing(POSTER_SPACING)
        for poster in posters:
            strip_layout.addWidget(poster)
        strip_layout.addStretch()

        self.scroll = _SidewaysScrollArea()
        self.scroll.setWidgetResizable(True)
        # No visible scrollbars: the ‹ › buttons and touchpad swipes scroll it
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(strip)
        self.scroll.setFixedHeight(strip.sizeHint().height())
        layout.addWidget(self.scroll)

        self._animation = QPropertyAnimation(
            self.scroll.horizontalScrollBar(), b"value", self
        )
        self._animation.setDuration(SCROLL_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def scroll_by_page(self, direction: int) -> None:
        bar = self.scroll.horizontalScrollBar()
        step = POSTER_W + POSTER_SPACING
        page = max(step, (self.scroll.viewport().width() // step) * step)
        start = (
            self._animation.endValue()
            if self._animation.state() == QPropertyAnimation.State.Running
            else bar.value()
        )
        target = max(0, min(bar.maximum(), start + direction * page))
        self._animation.stop()
        self._animation.setStartValue(bar.value())
        self._animation.setEndValue(target)
        self._animation.start()


class HomePage(QWidget):
    search_requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._signals = _Signals(self)
        self._signals.sections.connect(self._on_sections)
        self._signals.image.connect(self._on_image)
        self._image_pool = QThreadPool(self)
        self._image_pool.setMaxThreadCount(IMAGE_THREADS)
        self._posters_by_url: dict[str, list[PosterCard]] = {}
        self._loaded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.greeting = QLabel()
        self.greeting.setObjectName("pageTitle")
        layout.addWidget(self.greeting)
        self.subtitle = QLabel()
        self.subtitle.setObjectName("hint")
        layout.addWidget(self.subtitle)
        layout.addSpacing(12)

        self.pages = QStackedWidget()
        self.loading_label = QLabel("Looking at the night sky for anime...")
        self.loading_label.setObjectName("hint")
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pages.addWidget(self.loading_label)

        self.content = QWidget()
        self.rows_layout = QVBoxLayout(self.content)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(28)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.content)
        self.pages.addWidget(scroll)

        message_page = QWidget()
        message_layout = QVBoxLayout(message_page)
        message_layout.addStretch()
        self.message_label = QLabel()
        self.message_label.setObjectName("hint")
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setWordWrap(True)
        message_layout.addWidget(self.message_label)
        retry = QPushButton("Try again")
        retry.setFixedSize(120, 38)
        retry.setCursor(Qt.CursorShape.PointingHandCursor)
        retry.clicked.connect(self.refresh)
        message_layout.addWidget(retry, alignment=Qt.AlignmentFlag.AlignCenter)
        message_layout.addStretch()
        self.pages.addWidget(message_page)
        layout.addWidget(self.pages, stretch=1)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._update_greeting()

    def _update_greeting(self) -> None:
        now = datetime.datetime.now()
        season, year = season_of(now.date())
        self.greeting.setText(_greeting(now.hour))
        self.subtitle.setText(
            f"What's airing in {season.title()} {year}. Click a show to search for it."
        )

    def load_once(self) -> None:
        """Fetch the lists the first time the page is shown."""
        if not self._loaded:
            self.refresh()

    def refresh(self) -> None:
        self._loaded = True
        self._update_greeting()
        self.pages.setCurrentIndex(LOADING)
        QThreadPool.globalInstance().start(_SectionsJob(self._signals))

    def _on_sections(self, sections: list, error: str) -> None:
        if error or not sections:
            self.message_label.setText(error or "AniList returned no anime.")
            self.pages.setCurrentIndex(MESSAGE)
            self._loaded = False  # try again next time the page is opened
            return
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._posters_by_url.clear()
        for heading, entries in sections:
            posters = []
            for entry in entries:
                poster = PosterCard(entry)
                poster.clicked.connect(self.search_requested)
                posters.append(poster)
                if entry.cover_url:
                    self._posters_by_url.setdefault(entry.cover_url, []).append(poster)
            self.rows_layout.addWidget(PosterRow(heading, posters))
        self.rows_layout.addStretch()
        self.pages.setCurrentIndex(CONTENT)
        for url in self._posters_by_url:
            self._image_pool.start(_ImageJob(url, self._signals))

    def _on_image(self, url: str, data: bytes) -> None:
        for poster in self._posters_by_url.get(url, []):
            poster.set_cover(data)

    def shutdown(self) -> None:
        self._image_pool.clear()
