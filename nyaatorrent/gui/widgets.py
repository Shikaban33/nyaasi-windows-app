"""Reusable widgets: search result cards and download rows."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import (
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.anime_info import fetch_anime_info, fetch_image, guess_title
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.release_checks import (
    parse_release,
    quality_chips,
    safety_badges,
    safety_check,
    safety_reasons,
)
from nyaatorrent.gui.anime_details import AnimeDetailsPanel, rounded_cover
from nyaatorrent.gui.flow_layout import FlowLayout
from nyaatorrent.gui.styles import badge_style, palette, set_role
from nyaatorrent.gui.utils import plain_tooltip, short_date


class ElidingLabel(QLabel):
    """A label that shortens its text with "..." instead of growing the layout."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        # Shows torrent and file names: never interpret them as HTML
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text: str) -> None:
        self._full_text = text
        self._update_elided_text()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(0, super().sizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self) -> None:
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, self.width()
        )
        super().setText(elided)


def badge(text: str) -> QLabel:
    """A small tinted pill, used for size/seeders/leechers (see badge_style)."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return label


def _title_label(text: str, selectable: bool = True) -> ElidingLabel:
    label = ElidingLabel(text)
    label.setObjectName("cardTitle")
    label.setToolTip(plain_tooltip(text))
    if selectable:
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _pill_button(text: str, variant: str = "") -> QPushButton:
    """A card action button; variant is "primary" or "" (glass)."""
    btn = QPushButton(text)
    btn.setObjectName(variant)
    btn.setFixedSize(108, 32)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


HEART_ICON_SIZE = 16


def heart_icon(color: str, filled: bool, size: int = HEART_ICON_SIZE) -> QIcon:
    """A heart drawn as a vector, so it looks the same with every font."""
    scale = 3  # draw large so it stays sharp on high-DPI screens
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    s = size * scale / 100
    path = QPainterPath()
    path.moveTo(50 * s, 88 * s)
    path.cubicTo(12 * s, 62 * s, 2 * s, 42 * s, 10 * s, 26 * s)
    path.cubicTo(20 * s, 6 * s, 44 * s, 6 * s, 50 * s, 26 * s)
    path.cubicTo(56 * s, 6 * s, 80 * s, 6 * s, 90 * s, 26 * s)
    path.cubicTo(98 * s, 42 * s, 88 * s, 62 * s, 50 * s, 88 * s)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 9 * s)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(QColor(color) if filled else Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)


def _rgba(color: QColor, alpha: int) -> str:
    c = QColor(color)
    c.setAlpha(alpha)
    return c.name(QColor.NameFormat.HexArgb)


EXPAND_MS = 400  # card growing/shrinking
DETAILS_GAP = 10  # space between the card's top part and its details
EDGE_MARGIN = 12  # keep an expanding card this far from the list's edges
LOOKUP_GRACE_MS = 800  # open anyway (showing "Looking up...") after this
THUMB_W, THUMB_H, THUMB_RADIUS = 48, 68, 8  # the card's cover thumbnail

_cover_pool: QThreadPool | None = None


def _covers() -> QThreadPool:
    """One cover lookup at a time: a search shows many cards, often of the
    same show (answered from the cache after the first), and AniList only
    allows so many requests a minute. Cards of one show don't need a shared
    job: anime_info already answers them from memory after the first, and
    rounded_cover decodes the image once."""
    global _cover_pool
    if _cover_pool is None:
        _cover_pool = QThreadPool()
        _cover_pool.setMaxThreadCount(1)
    return _cover_pool


class _CoverSignals(QObject):
    done = Signal(int, bytes)  # request id, image bytes (empty: no cover)


class _CoverJob(QRunnable):
    """Find a show's cover (from its title, or straight from a cover URL)
    and download a small version of it."""

    def __init__(
        self, request_id: int, title: str, url: str, signals: _CoverSignals
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._title = title
        self._url = url
        self._signals = signals

    def run(self) -> None:
        if not shiboken6.isValid(self._signals):
            return  # the card is gone (a new search): don't ask AniList
        data = b""
        try:
            url = self._url
            if not url:
                info = fetch_anime_info(self._title)
                url = (info.thumb_url or info.cover_url) if info else ""
            if url:
                data = fetch_image(url)
        except (OSError, ValueError, KeyError):
            pass  # no cover: the card keeps its empty frame
        try:
            self._signals.done.emit(self._request_id, data)
        except RuntimeError:
            pass  # the card was deleted meanwhile


class _Reveal(QWidget):
    """Shows its child through a window whose height animates, so the child
    is revealed (clipped), never squashed. The child keeps its natural size.

    The gap above the details is inside the window, so a folded card (height
    0) is exactly as tall as a card that was never opened: no jump when the
    animation starts or ends.
    """

    def __init__(self, child: QWidget) -> None:
        super().__init__()
        self.child = child
        child.setParent(self)
        self.setFixedHeight(0)

    def _child_height(self) -> int:
        w = self.width()
        height = self.child.minimumSizeHint().height()
        if self.child.hasHeightForWidth() and w > 0:
            height = max(height, self.child.heightForWidth(w))
        else:
            height = max(height, self.child.sizeHint().height())
        return height

    def natural_height(self) -> int:
        return DETAILS_GAP + self._child_height()

    def place_child(self) -> None:
        self.child.setGeometry(0, DETAILS_GAP, self.width(), self._child_height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.place_child()


def _flush_layouts() -> None:
    """Apply pending layout changes now, from the card up to the list, so the
    card, the cards below it and the scroll range all move in the same frame
    (by default each level catches up one event later: visible jitter).
    Card, group section, list, scroll area: a few levels, with room to spare."""
    for _ in range(6):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


def _scroll_area_of(widget: QWidget) -> QAbstractScrollArea | None:
    area = widget.parentWidget()
    while area is not None and not isinstance(area, QAbstractScrollArea):
        area = area.parentWidget()
    return area


class _Anchor:
    """The card the user clicked stays put on screen while cards grow and
    shrink around it; the list scrolls along with the animation instead of
    jumping (or gliding afterwards)."""

    card: ResultCard | None = None
    y = 0  # its top, in the list's viewport, when it was clicked

    @classmethod
    def take(cls, card: ResultCard) -> None:
        area = _scroll_area_of(card)
        cls.card = card if area is not None else None
        if area is not None:
            cls.y = card.mapTo(area.viewport(), card.rect().topLeft()).y()

    @classmethod
    def hold(cls) -> None:
        card = cls.card
        if card is None or not shiboken6.isValid(card) or not card.isVisible():
            return
        area = _scroll_area_of(card)
        if area is None:
            return
        view = area.viewport().height()
        top = card.mapTo(area.viewport(), card.rect().topLeft()).y()
        wanted = cls.y
        if card.is_expanded:
            # Opening near the bottom: slide up just enough to show it all,
            # but never push its top out of view
            fits_at = max(EDGE_MARGIN, view - card.height() - EDGE_MARGIN)
            wanted = min(cls.y, fits_at)
        bar = area.verticalScrollBar()
        bar.setValue(bar.value() + top - wanted)


MAX_VARIANT_PILLS = 4  # more qualities than this: a dropdown


def _variant_tip(result: SearchResult) -> str:
    return plain_tooltip(f"{result.size} · {result.seeders} seeders")


class ResultCard(QFrame):
    """One torrent (search result or favorite) on a glass card.

    With `variants` ((label, result) pairs, the same release in other
    qualities), a picker in the stats row switches the card between them
    (on_variant(card, result) decides, else set_result).

    With details=True, clicking the card expands it in place to show the
    show's details from AniList; clicking its top row again folds it back.
    With a cache_dir, its Episodes button lists the torrent's episodes (see
    EpisodeList); picking one calls on_watch(result, episode_path).
    """

    expanded = Signal(object)  # this card, after it started expanding
    interested = Signal(object)  # the result, when its details or episodes open

    def __init__(
        self,
        result: SearchResult,
        dark: bool,
        on_download: Callable[[str, str], None],
        on_watch: Callable[..., None],
        on_toggle_favorite: Callable[[ResultCard], None],
        is_favorite: bool = False,
        info: str = "",
        details: bool = False,
        progress: dict[str, Any] | None = None,
        cache_dir: Path | None = None,
        variants: Sequence[tuple[str, SearchResult]] = (),
        on_variant: Callable[[ResultCard, SearchResult], None] | None = None,
    ) -> None:
        super().__init__()
        self.result = result
        self._on_watch = on_watch
        self._progress = progress
        self._cache_dir = cache_dir
        self._episodes = None  # EpisodeList, made the first time it opens
        self._details_enabled = details
        self._panel: AnimeDetailsPanel | None = None
        self._reveal: _Reveal | None = None
        self._waiting_to_open = False
        self._grace_timer = QTimer(self)
        self._grace_timer.setSingleShot(True)
        self._grace_timer.setInterval(LOOKUP_GRACE_MS)
        self._grace_timer.timeout.connect(self._open)
        self._is_expanded = False
        self._height_anim: QVariantAnimation | None = None
        if details:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Click for anime details")
        self.is_favorite = is_favorite
        self._dark = dark
        self.setObjectName("card")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Height for width: the stats row wraps onto a second line in a narrow
        # window, and a Fixed height (one line's) would cut that line off
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(0)  # the details bring their own gap (see _Reveal)
        self._layout = outer
        head = QHBoxLayout()
        head.setSpacing(14)
        self.thumb: QLabel | None = None
        self._cover_request = 0
        if details:
            # The show's cover from AniList, guessed from the release name
            self.thumb = QLabel()
            self.thumb.setObjectName("thumb")
            self.thumb.setFixedSize(THUMB_W, THUMB_H)
            head.addWidget(self.thumb, alignment=Qt.AlignmentFlag.AlignTop)
            self._cover_signals = _CoverSignals(self)
            self._cover_signals.done.connect(self._show_cover)
            self._load_cover(title=guess_title(result.name))
        layout = QVBoxLayout()
        layout.setSpacing(10)
        head.addLayout(layout, stretch=1)
        outer.addLayout(head)

        top = QHBoxLayout()
        top.setSpacing(8)
        # Not selectable when the card is clickable (labels would eat the click)
        self._title = _title_label(result.name, not details)
        top.addWidget(self._title, stretch=1)

        self.favorite_btn = QPushButton()
        self.favorite_btn.setFixedSize(40, 32)
        self.favorite_btn.setIconSize(QSize(HEART_ICON_SIZE, HEART_ICON_SIZE))
        self.favorite_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorite_btn.clicked.connect(lambda: on_toggle_favorite(self))
        top.addWidget(self.favorite_btn)

        # The buttons read self.result when clicked: the quality picker can
        # switch the card to another variant of the release
        watch_btn = _pill_button("▶  Watch", "primary")
        watch_btn.setToolTip("Stream it now, while it downloads")
        watch_btn.clicked.connect(lambda: on_watch(self.result))
        top.addWidget(watch_btn)

        download_btn = _pill_button("Download")
        download_btn.clicked.connect(
            lambda: on_download(self.result.magnet, self.result.name, self.result.size)
        )
        top.addWidget(download_btn)
        if cache_dir is not None:
            self.episodes_btn = _pill_button("Episodes")
            self.episodes_btn.setToolTip("List the episodes and pick one to watch")
            self.episodes_btn.clicked.connect(self.toggle_episodes)
            top.addWidget(self.episodes_btn)
        layout.addLayout(top)

        # Wraps onto a second line when the window is narrow
        self._stats = FlowLayout(h_spacing=6, v_spacing=6)
        self._fixed: list[QWidget] = []  # the quality picker: kept
        self._variants = list(variants) if len(variants) > 1 else []
        self._on_variant = on_variant
        self._picker_buttons: list[QPushButton] = []
        self._picker_combo: QComboBox | None = None
        if self._variants:
            self._fixed.append(self._make_picker())
        for widget in self._fixed:
            self._stats.addWidget(widget)
        self._badges: list[tuple[QLabel, str]] = []
        self._info_label: QLabel | None = None
        self._fill_stats(info)
        layout.addLayout(self._stats)

        self.apply_theme(dark)

    # ── Stats row and quality variants ────────────────────────────────────────

    def _fill_stats(self, info: str) -> None:
        """(Re)make the badges of self.result after the quality picker: size,
        seeders, leechers, trusted, date, what the name says (1080p, HEVC...),
        warnings and the "Last watched" line."""
        for label, _color in self._badges:
            self._stats.removeWidget(label)
            label.deleteLater()
        if self._info_label is not None:
            self._stats.removeWidget(self._info_label)
            self._info_label.deleteLater()
            self._info_label = None
        result = self.result
        badges = [
            (badge(result.size), "primary"),
            (badge(f"{result.seeders} seeders"), "ok"),
            (badge(f"{result.leechers} leechers"), "warn"),
        ]
        if result.trusted:
            badges.append((badge("Trusted"), "ok"))
        if date := short_date(result.date):
            badges.append((badge(date), "muted"))
        # What the name says (1080p, HEVC, 10-bit...) and warnings (release-picker)
        parsed = parse_release(result.name)
        chips = quality_chips(parsed)
        if self._variants and parsed.resolution.label in chips:
            chips.remove(parsed.resolution.label)  # the picker shows it
        badges += [(badge(chip), "muted") for chip in chips]
        check = safety_check(result.name, result.size)
        reasons = "\n".join(safety_reasons(check))
        for text, danger in safety_badges(check):
            warning = badge(f"⚠ {text}")
            warning.setToolTip(plain_tooltip(reasons))
            badges.append((warning, "error" if danger else "warn"))
        self._badges = badges
        for label, _color in badges:
            self._stats.addWidget(label)
        if info:  # e.g. "Last watched: Episode 05 at 12:34"
            self._info_label = QLabel(info)
            self._info_label.setTextFormat(Qt.TextFormat.PlainText)  # episode names
            self._info_label.setObjectName("info")
            self._info_label.setContentsMargins(6, 0, 0, 0)
            self._stats.addWidget(self._info_label)

    def _make_picker(self) -> QWidget:
        """The release's qualities: segmented pills, or a dropdown for many."""
        current = next(
            (i for i, (_l, r) in enumerate(self._variants) if r is self.result), 0
        )
        if len(self._variants) > MAX_VARIANT_PILLS:
            combo = QComboBox()
            combo.setObjectName("variantBox")
            combo.setFixedHeight(32)
            combo.setCursor(Qt.CursorShape.PointingHandCursor)
            combo.setToolTip("Other qualities of this release")
            for i, (label, result) in enumerate(self._variants):
                combo.addItem(label)
                combo.setItemData(i, _variant_tip(result), Qt.ItemDataRole.ToolTipRole)
            combo.setCurrentIndex(current)
            combo.currentIndexChanged.connect(self._on_variant_index)
            self._picker_combo = combo
            return combo
        box = QFrame()
        box.setObjectName("seg")
        box.setFixedHeight(32)
        line = QHBoxLayout(box)
        line.setContentsMargins(2, 2, 2, 2)
        line.setSpacing(2)
        group = QButtonGroup(box)
        group.setExclusive(True)
        for i, (label, result) in enumerate(self._variants):
            btn = QPushButton(label)
            btn.setObjectName("segBtn")
            btn.setCheckable(True)
            btn.setChecked(i == current)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(_variant_tip(result))
            btn.clicked.connect(lambda _c=False, i=i: self._on_variant_index(i))
            group.addButton(btn)
            line.addWidget(btn)
            self._picker_buttons.append(btn)
        return box

    def _on_variant_index(self, index: int) -> None:
        if not 0 <= index < len(self._variants):
            return
        result = self._variants[index][1]
        if result is self.result:
            return
        if self._on_variant is not None:
            self._on_variant(self, result)  # calls set_result with its state
        else:
            self.set_result(result)

    @property
    def variants(self) -> list[SearchResult]:
        """The release's quality variants (empty for a card of one)."""
        return [result for _label, result in self._variants]

    def set_result(
        self,
        result: SearchResult,
        is_favorite: bool | None = None,
        info: str = "",
        progress: dict[str, Any] | None = None,
    ) -> None:
        """Show another variant of the same release: its title, badges,
        warnings, numbers, heart and "Last watched". The episode list goes
        (it is made again for this variant when opened); the cover and the
        AniList details stay (same show)."""
        self.result = result
        self._progress = progress
        self._title.setText(result.name)
        self._title.setToolTip(plain_tooltip(result.name))
        if self._episodes is not None:
            episodes, self._episodes = self._episodes, None
            self._layout.removeWidget(episodes)
            episodes.hide()
            episodes.deleteLater()
        for i, (_label, variant) in enumerate(self._variants):
            if variant is result:
                if self._picker_combo is not None:
                    self._picker_combo.blockSignals(True)
                    self._picker_combo.setCurrentIndex(i)
                    self._picker_combo.blockSignals(False)
                elif i < len(self._picker_buttons):
                    self._picker_buttons[i].setChecked(True)
        self._fill_stats(info)
        if is_favorite is not None:
            self.is_favorite = is_favorite
        self.apply_theme(self._dark)
        if self._is_expanded or self._waiting_to_open:
            self.interested.emit(result)  # looking at it: get this one ready

    def toggle_episodes(self) -> None:
        """Show or hide the episode list (between the stats and the details)."""
        if self._episodes is None:
            # Imported here: episode_list uses this module's widgets
            from nyaatorrent.gui.episode_list import EpisodeList

            self._episodes = EpisodeList(
                self.result,
                self._cache_dir,
                self._progress,
                lambda path: self._on_watch(self.result, path),
            )
            # Under the card's top part, above the details (if open)
            self._layout.insertWidget(1, self._episodes)
            self.interested.emit(self.result)
        else:
            self._episodes.setVisible(self._episodes.isHidden())
            if not self._episodes.isHidden():
                self._episodes.scroll_to_current()  # back at their episode
                self.interested.emit(self.result)

    def _load_cover(self, title: str = "", url: str = "") -> None:
        self._cover_request += 1
        _covers().start(_CoverJob(self._cover_request, title, url, self._cover_signals))

    def _show_cover(self, request_id: int, data: bytes) -> None:
        if request_id != self._cover_request:
            return  # an older lookup finishing late
        # Cards of the same show share one decoded cover (see rounded_cover)
        pixmap = rounded_cover(data, THUMB_W, THUMB_H, THUMB_RADIUS)
        if pixmap is not None:
            self.thumb.setPixmap(pixmap)
        else:
            self.thumb.clear()

    def _on_info_found(self, info: object) -> None:
        """The details found a (maybe different) show: show its cover."""
        url = info.thumb_url or info.cover_url
        if url and self.thumb is not None:
            self._load_cover(url=url)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        # Only the card's own top part toggles; clicks in the details don't
        in_header = self._reveal is None or pos.y() < self._reveal.y()
        if (
            self._details_enabled
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(pos)
            and in_header
        ):
            self.toggle_details()
        super().mouseReleaseEvent(event)

    # ── Expanding details ─────────────────────────────────────────────────────
    #
    # Clicking starts the AniList lookup and the card glows; it opens in one
    # smooth motion once the details are in (usually a moment, instant when
    # cached), or after LOOKUP_GRACE_MS showing "Looking up...".

    @property
    def is_expanded(self) -> bool:
        return self._is_expanded

    def toggle_details(self) -> None:
        _Anchor.take(self)
        if self._is_expanded or self._waiting_to_open:
            self.collapse_details()
        else:
            self.expand_details()

    def expand_details(self) -> None:
        if self._is_expanded or self._waiting_to_open:
            return
        self.interested.emit(self.result)
        if self._panel is None:
            self._panel = AnimeDetailsPanel(self.result.name, self._dark)
            self._reveal = _Reveal(self._panel)
            self._layout.addWidget(self._reveal)
            self._panel.content_changed.connect(self._on_details_changed)
            self._panel.info_found.connect(self._on_info_found)
        self._set_expanded_style(True)
        self.expanded.emit(self)
        if self._panel.is_ready:
            self._open()
        else:
            self._waiting_to_open = True
            self.setCursor(Qt.CursorShape.BusyCursor)
            self._grace_timer.start()

    def _open(self) -> None:
        self._waiting_to_open = False
        self._grace_timer.stop()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._is_expanded = True
        _Anchor.take(self)  # where it is now (the list may have scrolled)
        _flush_layouts()
        self._reveal.place_child()
        self._animate_height(self._reveal.natural_height())

    def collapse_details(self) -> None:
        self._set_expanded_style(False)
        if self._waiting_to_open:  # clicked again before it opened
            self._waiting_to_open = False
            self._grace_timer.stop()
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        if not self._is_expanded or self._reveal is None:
            return
        self._is_expanded = False
        self._animate_height(0)

    def _on_details_changed(self) -> None:
        if self._waiting_to_open and self._panel.is_ready:
            self._open()
        elif self._is_expanded and self._reveal is not None:
            # e.g. "Look up" with a corrected name: settle to the new size
            self._reveal.place_child()
            target = self._reveal.natural_height()
            if abs(target - self._reveal.height()) > 2:
                if _Anchor.card is self or not self._animating_any():
                    _Anchor.take(self)
                self._animate_height(target)

    def _animate_height(self, target: int) -> None:
        reveal = self._reveal
        if self._height_anim is not None:
            self._height_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(EXPAND_MS)
        # Starts gently and settles gently: no sudden first step
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.setStartValue(reveal.height())
        anim.setEndValue(target)

        def step(value: int) -> None:
            reveal.setFixedHeight(int(value))
            _flush_layouts()
            _Anchor.hold()

        anim.valueChanged.connect(step)
        self._height_anim = anim
        anim.start()

    def _animating_any(self) -> bool:
        anim = _Anchor.card._height_anim if _Anchor.card is not None else None
        try:
            return anim is not None and anim.state() == anim.State.Running
        except RuntimeError:  # that card is gone
            return False

    def _set_expanded_style(self, on: bool) -> None:
        self.setProperty("expanded", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_favorite(self, on: bool) -> None:
        self.is_favorite = on
        p = palette(self._dark)
        color = QColor(p["rose"] if on else p["faint"])
        rose = QColor(p["rose"])
        self.favorite_btn.setIcon(heart_icon(color.name(), filled=on))
        self.favorite_btn.setToolTip(
            "Remove from favorites" if on else "Add to favorites"
        )
        self.favorite_btn.setStyleSheet(
            f"QPushButton {{ background-color: {_rgba(rose, 36 if on else 0)};"
            f" border: 1px solid {_rgba(color, 120 if on else 80)};"
            " border-radius: 12px; padding: 0; }"
            f"QPushButton:hover {{ background-color: {_rgba(rose, 60)};"
            f" border: 1px solid {_rgba(rose, 160)}; }}"
        )

    def apply_theme(self, dark: bool) -> None:
        self._dark = dark
        p = palette(dark)
        for label, color in self._badges:
            label.setStyleSheet(badge_style(p[color]))
        self.set_favorite(self.is_favorite)
        if self._panel is not None:
            self._panel.apply_theme(dark)


class DownloadRow(QFrame):
    """A row in the Downloads list.

    Used both for downloads in progress (with a Cancel button) and for files
    that already exist in the download folder (shown as complete).
    """

    def __init__(self, name: str, in_progress: bool) -> None:
        super().__init__()
        # The file/folder name as it appears on disk (may be updated once the
        # torrent's metadata is known).
        self.real_name = name
        self.setObjectName("card")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(76)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(14)

        self.checkbox = QCheckBox()
        layout.addWidget(self.checkbox)

        icon = QLabel("FILE")
        icon.setObjectName("fileIcon")
        icon.setFixedSize(44, 44)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)

        info = QVBoxLayout()
        info.setSpacing(2)
        info.addWidget(_title_label(name))
        self.status_label = QLabel()
        info.addWidget(self.status_label)
        layout.addLayout(info, stretch=1)

        progress_box = QVBoxLayout()
        progress_box.setSpacing(4)
        progress_box.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedSize(180, 6)
        progress_box.addWidget(self.progress_bar)

        self.percent_label = QLabel()
        set_role(self.percent_label, "muted")
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        progress_box.addWidget(self.percent_label)
        layout.addLayout(progress_box)

        # Shown once the item is complete and contains a video
        self.watch_button = _pill_button("▶  Watch", "primary")
        self.watch_button.setFixedWidth(96)
        self.watch_button.setToolTip("Play it in the built-in player")
        self.watch_button.hide()
        layout.addWidget(self.watch_button)

        self.cancel_button: QPushButton | None = None
        self.pause_button: QPushButton | None = None
        if in_progress:
            self.pause_button = _pill_button("Pause")
            self.pause_button.setFixedWidth(84)
            self.pause_button.setToolTip("Pause or resume this download")
            layout.addWidget(self.pause_button)
            self.cancel_button = QPushButton("Cancel")
            self.cancel_button.setObjectName("danger")
            self.cancel_button.setFixedSize(84, 32)
            self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(self.cancel_button)
            self.set_status("Waiting...", "muted")
            self.set_progress(0.0)
        else:
            self.mark_complete()

    @property
    def is_selected(self) -> bool:
        return self.checkbox.isChecked()

    def set_watchable(self, on: bool) -> None:
        self.watch_button.setVisible(on)

    def set_status(self, text: str, role: str) -> None:
        """`role` is one of info, ok, warn, error, muted (see styles)."""
        self.status_label.setText(text)
        set_role(self.status_label, role)

    def set_progress(self, percent: float, info: str = "") -> None:
        self.progress_bar.setValue(int(percent * 10))
        self.percent_label.setText(f"{percent:.1f}%")
        if info:
            self.set_status(info, "info")

    def mark_complete(self) -> None:
        self.set_progress(100.0)
        self.set_status("Complete", "ok")
        if self.cancel_button:
            self.cancel_button.hide()
        if self.pause_button:
            self.pause_button.hide()

    def set_paused(self, paused: bool) -> None:
        if self.pause_button:
            self.pause_button.setText("Resume" if paused else "Pause")
        if paused:
            self.set_status("Paused", "muted")
