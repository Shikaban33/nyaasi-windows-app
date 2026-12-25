"""A show's details (score, genres, synopsis) from AniList, shown inside a
result card that expands to reveal them (see ResultCard, which shows the
cover itself)."""

from __future__ import annotations

import hashlib
from collections import OrderedDict

from PySide6.QtCore import QObject, QRectF, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.anime_info import (
    AnimeInfo,
    RateLimitedError,
    fetch_anime_info,
    guess_title,
)
from nyaatorrent.gui.styles import badge_style, palette
from nyaatorrent.gui.utils import plain_tooltip

COVER_W, COVER_H = 156, 222
COVER_RADIUS = 14
SYNOPSIS_MAX_CHARS = 600


class _Signals(QObject):
    # request id, AnimeInfo or None, error message
    done = Signal(int, object, str)


class _Lookup(QRunnable):
    def __init__(self, request_id: int, title: str, signals: _Signals) -> None:
        super().__init__()
        self._request_id = request_id
        self._title = title
        self._signals = signals

    def run(self) -> None:
        info, error = None, ""
        try:
            # Opened or asked again by the user: retry a recent failure
            # (still one request when the card's cover lookup is running)
            info = fetch_anime_info(self._title, retry_errors=True)
        except RateLimitedError as exc:
            error = str(exc)
        except OSError as exc:
            error = f"Couldn't reach AniList: {exc}"
        except (ValueError, KeyError) as exc:
            error = f"Unexpected answer from AniList: {exc}"
        try:
            self._signals.done.emit(self._request_id, info, error)
        except RuntimeError:
            pass  # the card was deleted meanwhile


def _format_wait(seconds: int) -> str:
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {rest // 60}m" if hours else f"{rest // 60}m"


def _short(text: str, limit: int = SYNOPSIS_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:") + "…"


COVER_CACHE_SIZE = 256  # finished covers kept in memory (a card's is ~50 KB)

# (image hash, width, height, radius) -> rounded cover, or None if the bytes
# aren't an image. GUI thread only, like every QPixmap.
_rounded_covers: OrderedDict[tuple[bytes, int, int, int], QPixmap | None] = (
    OrderedDict()
)


def rounded_cover(
    data: bytes, width: int = COVER_W, height: int = COVER_H, radius: int = COVER_RADIUS
) -> QPixmap | None:
    """The image cropped to width x height with rounded corners (None if the
    data isn't an image).

    Remembered (the last COVER_CACHE_SIZE): a search often shows dozens of
    releases of one show, and decoding and rounding its cover once per card
    stalled the GUI thread. The pixmap is shared, so callers must not paint
    on it. Call it on the GUI thread only.
    """
    if not data:
        return None
    key = (hashlib.blake2b(data, digest_size=16).digest(), width, height, radius)
    if key in _rounded_covers:
        _rounded_covers.move_to_end(key)
        return _rounded_covers[key]
    pixmap = _draw_rounded(data, width, height, radius)
    _rounded_covers[key] = pixmap
    while len(_rounded_covers) > COVER_CACHE_SIZE:
        _rounded_covers.popitem(last=False)
    return pixmap


def clear_cover_cache() -> None:
    """Forget the finished covers (tests)."""
    _rounded_covers.clear()


def _draw_rounded(data: bytes, width: int, height: int, radius: int) -> QPixmap | None:
    source = QPixmap()
    if not source.loadFromData(data):
        return None
    scale = 2  # sharp on high-DPI screens
    w, h = width * scale, height * scale
    scaled = source.scaled(
        w,
        h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    result = QPixmap(w, h)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), radius * scale, radius * scale)
    painter.setClipPath(clip)
    painter.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
    painter.end()
    result.setDevicePixelRatio(scale)
    return result


def _link_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setFixedHeight(32)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


class AnimeDetailsPanel(QWidget):
    """Looks a torrent's show up on AniList and shows what it finds.

    Emits content_changed when its height may have changed (loading ->
    details), so the card around it can animate to the new size.
    """

    content_changed = Signal()
    info_found = Signal(object)  # the AnimeInfo shown, e.g. after "Look up"

    def __init__(self, release_name: str, dark: bool) -> None:
        super().__init__()
        self._dark = dark
        self._info: AnimeInfo | None = None
        self._request_id = 0
        self._signals = _Signals(self)
        self._signals.done.connect(self._on_lookup_done)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 2)
        layout.setSpacing(14)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)

        # These show the title guessed from the (anyone's) torrent name: never
        # read them as HTML (an <img> could make Qt load a network-share file)
        self.loading_label = QLabel()
        self.loading_label.setTextFormat(Qt.TextFormat.PlainText)
        self.loading_label.setObjectName("hint")
        layout.addWidget(self.loading_label)
        self.message_label = QLabel()
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setObjectName("hint")
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        self.details = self._build_details()
        layout.addWidget(self.details)

        # Fix the guess if it found the wrong show
        search = QHBoxLayout()
        search.setSpacing(8)
        hint = QLabel("Not the right show?")
        hint.setObjectName("hint")
        search.addWidget(hint)
        search.addStretch()
        self.query_entry = QLineEdit(guess_title(release_name))
        self.query_entry.setFixedSize(260, 32)
        self.query_entry.setToolTip(plain_tooltip(f"Guessed from: {release_name}"))
        self.query_entry.returnPressed.connect(self.lookup)
        search.addWidget(self.query_entry)
        look_up = _link_button("Look up")
        look_up.clicked.connect(self.lookup)
        search.addWidget(look_up)
        layout.addLayout(search)

        self.lookup()

    def _build_details(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(20)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.title_label = QLabel()
        self.title_label.setObjectName("detailTitle")
        self.title_label.setWordWrap(True)
        right.addWidget(self.title_label)
        self.subtitle_label = QLabel()
        self.subtitle_label.setObjectName("hint")
        self.subtitle_label.setWordWrap(True)
        right.addWidget(self.subtitle_label)
        self.facts_row = QHBoxLayout()
        self.facts_row.setSpacing(6)
        right.addLayout(self.facts_row)
        self.genres_row = QHBoxLayout()
        self.genres_row.setSpacing(6)
        right.addLayout(self.genres_row)
        self.extra_label = QLabel()
        self.extra_label.setObjectName("info")
        right.addWidget(self.extra_label)
        self.synopsis = QLabel()
        # Unescaped from AniList's HTML: "&lt;img ...&gt;" would be a real tag
        self.synopsis.setTextFormat(Qt.TextFormat.PlainText)
        self.synopsis.setWordWrap(True)
        self.synopsis.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.synopsis.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        right.addWidget(self.synopsis)

        links = QHBoxLayout()
        links.setSpacing(8)
        self.open_button = _link_button("Open on AniList")
        self.open_button.clicked.connect(
            lambda: self._open_url(self._info.url if self._info else "")
        )
        links.addWidget(self.open_button)
        self.mal_button = _link_button("Open on MyAnimeList")
        self.mal_button.clicked.connect(
            lambda: self._open_url(self._info.mal_url if self._info else "")
        )
        links.addWidget(self.mal_button)
        links.addStretch()
        right.addLayout(links)
        right.addStretch()
        row.addLayout(right, stretch=1)
        return page

    @property
    def is_ready(self) -> bool:
        """True once there is something to show (details or a message)."""
        return not self.loading_label.isVisibleTo(self)

    # ── Lookup ────────────────────────────────────────────────────────────────

    def lookup(self) -> None:
        title = self.query_entry.text().strip()
        if not title:
            return
        self._request_id += 1
        self.loading_label.setText(f"Looking up “{title}” on AniList...")
        self._show_only(self.loading_label)
        QThreadPool.globalInstance().start(
            _Lookup(self._request_id, title, self._signals)
        )

    def _show_only(self, widget: QWidget) -> None:
        for page in (self.loading_label, self.message_label, self.details):
            page.setVisible(page is widget)
        self.content_changed.emit()

    def _on_lookup_done(
        self, request_id: int, info: AnimeInfo | None, error: str
    ) -> None:
        if request_id != self._request_id:
            return  # an older lookup finishing late
        if error:
            self.message_label.setText(error)
            self._show_only(self.message_label)
        elif info is None:
            self.message_label.setText(
                f"No anime called “{self.query_entry.text().strip()}” on AniList. "
                "Try a shorter or different name below."
            )
            self._show_only(self.message_label)
        else:
            self._info = info
            self._render()
            self._show_only(self.details)
            self.info_found.emit(info)

    def _render(self) -> None:
        info = self._info
        if info is None:
            return
        p = palette(self._dark)
        self.title_label.setText(info.title)
        others = [t for t in (info.english, info.native) if t and t != info.title]
        self.subtitle_label.setText("  ·  ".join(others))
        self.subtitle_label.setVisible(bool(others))

        facts = []
        if info.score:
            facts.append((f"Score {info.score}%", "moon"))
        if info.format:
            facts.append((info.format, "primary"))
        if info.episodes:
            plural = "episode" if info.episodes == 1 else "episodes"
            facts.append((f"{info.episodes} {plural}", "primary"))
        if info.duration:
            facts.append((f"{info.duration} min", "primary"))
        if info.season:
            facts.append((info.season, "primary"))
        if info.status:
            color = "ok" if info.status == "Releasing" else "muted"
            facts.append((info.status, color))
        self._fill_chips(self.facts_row, facts, p)
        self._fill_chips(self.genres_row, [(g, "rose") for g in info.genres], p)

        extra = []
        if info.studio:
            extra.append(f"Studio: {info.studio}")
        if info.next_episode and info.next_episode_in:
            wait = _format_wait(info.next_episode_in)
            extra.append(f"Episode {info.next_episode} airs in {wait}")
        self.extra_label.setText("   ·   ".join(extra))
        self.extra_label.setVisible(bool(extra))

        self.synopsis.setText(_short(info.synopsis) or "No synopsis available.")
        self.synopsis.setToolTip(
            plain_tooltip(info.synopsis) if len(info.synopsis) > 600 else ""
        )
        self.open_button.setVisible(bool(info.url))
        self.mal_button.setVisible(bool(info.mal_url))

    def apply_theme(self, dark: bool) -> None:
        self._dark = dark
        self._render()  # chips are colored per theme

    @staticmethod
    def _fill_chips(
        row: QHBoxLayout, chips: list[tuple[str, str]], p: dict[str, str]
    ) -> None:
        while row.count():
            item = row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for text, color in chips:
            chip = QLabel(text)
            chip.setStyleSheet(badge_style(p[color]))
            row.addWidget(chip)
        row.addStretch()

    @staticmethod
    def _open_url(url: str) -> None:
        # Only web pages: never file:// or other schemes from fetched data
        if url.startswith("https://"):
            QDesktopServices.openUrl(QUrl(url))
