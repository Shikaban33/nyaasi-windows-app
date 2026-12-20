"""Floating widgets shown over the video: on-screen messages, subtitles and
the auto-hiding control bar used in fullscreen.

Qt draws video in a native window that ordinary child widgets can't be painted
on top of, so (like VLC's fullscreen controller) these are small frameless
top-level windows positioned over the video.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

OSD_DURATION_MS = 1200
HIDE_CONTROLS_AFTER_MS = 2500
MOUSE_POLL_MS = 150
CORNER_RADIUS = 20


class OsdLabel(QLabel):
    """A short message in the top-right corner of the video, e.g. "Volume 80%"."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # Transparent window so only the rounded background is drawn
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(
            "background-color: rgba(10, 14, 36, 0.85); color: #E9EBFA;"
            " font-size: 18px; font-weight: 300; padding: 10px 18px;"
            " border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 14px;"
        )
        self.setTextFormat(Qt.TextFormat.PlainText)  # messages include episode names
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(OSD_DURATION_MS)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, over: QWidget) -> None:
        """Show `text` near the top-right corner of the widget `over`."""
        if not shiboken6.isValid(over):
            return
        self.setText(text)
        self.adjustSize()
        corner = over.mapToGlobal(QPoint(over.width(), 0))
        self.move(corner.x() - self.width() - 24, corner.y() + 24)
        self.show()
        self.raise_()
        self._hide_timer.start()


class AutoHideBar(QWidget):
    """Holds the player controls at the bottom of the screen in fullscreen.

    It appears whenever the mouse moves and hides itself (and the mouse
    cursor) after a few seconds without movement, like VLC.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # The window itself is transparent; the rounded panel inside is drawn
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        panel = QFrame()
        panel.setObjectName("fullscreenBarPanel")
        panel.setStyleSheet(
            "#fullscreenBarPanel { background-color: rgba(10, 14, 36, 0.86);"
            " border: 1px solid rgba(255, 255, 255, 0.14);"
            f" border-radius: {CORNER_RADIUS}px; }}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)
        self._layout = QVBoxLayout(panel)
        self._layout.setContentsMargins(16, 10, 16, 10)
        self._content: QWidget | None = None
        self._cursor_widgets: list[QWidget] = []
        self._last_mouse_pos = QPoint()

        self._mouse_timer = QTimer(self)
        self._mouse_timer.setInterval(MOUSE_POLL_MS)
        self._mouse_timer.timeout.connect(self._check_mouse)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(HIDE_CONTROLS_AFTER_MS)
        self._hide_timer.timeout.connect(self._auto_hide)

    def start(
        self, content: QWidget, screen: QRect, cursor_widgets: list[QWidget]
    ) -> None:
        """Move `content` into the bar and place it at the bottom of `screen`.

        `cursor_widgets` get a hidden cursor while the bar is hidden.
        """
        self._content = content
        self._cursor_widgets = cursor_widgets
        self._layout.addWidget(content)
        content.show()
        self.adjustSize()
        width = int(screen.width() * 0.8)
        height = self.sizeHint().height()
        self.setGeometry(
            screen.x() + (screen.width() - width) // 2,
            screen.y() + screen.height() - height - 40,
            width,
            height,
        )
        # Polling the cursor works even over the native video window, which
        # doesn't forward mouse-move events to Qt widgets.
        self._last_mouse_pos = QCursor.pos()
        self._mouse_timer.start()
        self._reveal()

    def stop(self) -> QWidget | None:
        """Hide the bar and hand the content back to the caller."""
        self._mouse_timer.stop()
        self._hide_timer.stop()
        self._set_cursor_hidden(False)
        self.hide()
        content, self._content = self._content, None
        if content is not None:
            self._layout.removeWidget(content)
        return content

    def _check_mouse(self) -> None:
        pos = QCursor.pos()
        if pos != self._last_mouse_pos:
            self._last_mouse_pos = pos
            self._reveal()

    def _reveal(self) -> None:
        self.show()
        self.raise_()
        self._set_cursor_hidden(False)
        self._hide_timer.start()

    def _auto_hide(self) -> None:
        # Stay visible while the mouse is on the bar or a dropdown is open
        if self.geometry().contains(QCursor.pos()) or QApplication.activePopupWidget():
            self._hide_timer.start()
            return
        self.hide()
        self._set_cursor_hidden(True)

    def _set_cursor_hidden(self, hidden: bool) -> None:
        for widget in self._cursor_widgets:
            if not shiboken6.isValid(widget):
                continue  # deleted meanwhile
            if hidden:
                widget.setCursor(Qt.CursorShape.BlankCursor)
            else:
                widget.unsetCursor()


# ── Subtitles ─────────────────────────────────────────────────────────────────

SUBTITLE_FONT_FRACTION = 0.062  # text height, as a share of the video's
SUBTITLE_BOTTOM_FRACTION = 0.06  # gap below the subtitles, share of the height
SUBTITLE_BAND_LINES = 3  # the subtitle window has room for this many lines


@dataclass(frozen=True)
class SubtitleStyle:
    text: QColor
    background: QColor
    edge: str  # "Outline", "Shadow" or "None"
    size: float  # 1.0 = normal

    @classmethod
    def from_settings(cls, _settings: dict[str, Any] | None = None) -> SubtitleStyle:
        """The one subtitle style: white, bold, thick black outline, no box."""
        return cls(QColor("#FFFFFFFF"), QColor(0, 0, 0, 0), "Outline", 1.0)


def subtitle_font(video_height: int, style: SubtitleStyle) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(max(12, int(video_height * SUBTITLE_FONT_FRACTION * style.size)))
    font.setWeight(QFont.Weight.Bold)
    return font


def subtitle_height(lines: list[str], font: QFont) -> int:
    """Height of the subtitle block for `lines` in `font`."""
    metrics = QFontMetrics(font)
    pad = metrics.height() // 6
    return len(lines) * (metrics.height() + 2 * pad)


def paint_subtitle(
    painter: QPainter, rect: QRect, lines: list[str], font: QFont, style: SubtitleStyle
) -> None:
    """Draw `lines` centered at the bottom of `rect`: each line on its own
    background box (if any), with an outline or shadow (if any)."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    metrics = QFontMetrics(font)
    pad = metrics.height() // 6
    line_height = metrics.height() + 2 * pad
    y = rect.bottom() - len(lines) * line_height
    for line in lines:
        width = metrics.horizontalAdvance(line)
        x = rect.x() + (rect.width() - width) / 2
        if style.background.alpha():
            box = QRectF(x - 2 * pad, y, width + 4 * pad, line_height)
            painter.fillRect(box, style.background)
        path = QPainterPath()
        path.addText(x, y + pad + metrics.ascent(), font, line)
        if style.edge == "Outline":
            pen = QPen(QColor(0, 0, 0), max(3.0, font.pixelSize() / 6.5))
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
        elif style.edge == "Shadow":
            offset = max(2.0, font.pixelSize() / 14)
            painter.fillPath(path.translated(offset, offset), QColor(0, 0, 0, 200))
        painter.fillPath(path, style.text)
        y += line_height


class SubtitleOverlay(QWidget):
    """The current subtitle, drawn in the user's style over the bottom of the
    video. Qt's own subtitle drawing can't be styled (a fixed dark box), so
    the player hands the text to this instead.

    A frameless, click-through window owned by the main window (like the
    other overlays here, since nothing can be painted on the video itself);
    it follows the video widget around.
    """

    def __init__(
        self, parent: QWidget, video: QWidget, settings: dict[str, Any]
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._video: QWidget | None = video
        self._settings = settings  # read live: changes apply to the next line
        self._lines: list[str] = []
        self._font = QFont()
        self._style = SubtitleStyle.from_settings(settings)
        self._window: QWidget | None = None  # the main window, once known
        video.installEventFilter(self)

    def set_text(self, text: str) -> None:
        lines = [line for line in text.split("\n") if line.strip()]
        if lines == self._lines or self._video is None:
            return
        self._lines = lines
        self._style = SubtitleStyle.from_settings(self._settings)
        if not lines:
            self.update()  # stay put, just empty: hiding and showing again is slow
            return
        # Moving, resizing or raising a translucent window costs a lot, and
        # karaoke/typeset lines can change several times a second: when the
        # band already fits, only repaint
        if self.isVisible() and self._band_fits():
            self.update()
        else:
            self.place()

    def detach(self) -> None:
        """Stop following the video and its window for good, and hide (the
        player is stopping; it is deleted later)."""
        self._lines = []
        video, self._video = self._video, None
        if video is not None and shiboken6.isValid(video):
            video.removeEventFilter(self)
        self._video_gone()

    def _video_gone(self) -> bool:
        """True (and stop following the window) once the video widget is
        deleted or detached: the main window outlives the player and keeps
        sending events."""
        if self._video is not None and shiboken6.isValid(self._video):
            return False
        if self._window is not None and shiboken6.isValid(self._window):
            self._window.removeEventFilter(self)
        self._window = None
        if shiboken6.isValid(self):
            self.hide()
        return True

    def _band_fits(self) -> bool:
        if self._video_gone():
            return False
        font = subtitle_font(self._video.height(), self._style)
        return (
            font == self._font and subtitle_height(self._lines, font) <= self.height()
        )

    def place(self) -> None:
        """Size and move to the bottom of the video, or hide."""
        if self._video_gone():
            return
        video = self._video
        if video.window() is not self._window:
            # The player is put into the main window after it is made: follow
            # that window's moves and minimizing too
            self._window = video.window()
            self._window.installEventFilter(self)
        if not video.isVisible() or video.window().isMinimized():
            self.hide()
            return
        if not self._lines and not self.isVisible():
            return  # nothing to show yet
        self._font = subtitle_font(video.height(), self._style)
        # Room for a few lines, so most changes of text don't resize it
        lines = max(len(self._lines), SUBTITLE_BAND_LINES)
        height = subtitle_height(["X"] * lines, self._font) + 8
        height = max(height, subtitle_height(self._lines, self._font) + 8)
        bottom_gap = int(video.height() * SUBTITLE_BOTTOM_FRACTION)
        corner = video.mapToGlobal(QPoint(0, video.height() - bottom_gap - height))
        geometry = QRect(corner.x(), corner.y(), video.width(), height)
        if geometry != self.geometry():
            self.setGeometry(geometry)
        if not self.isVisible():
            self.show()
            self.raise_()
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.Hide,
            QEvent.Type.WindowStateChange,
        ):
            self.place()
        return False

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        paint_subtitle(
            painter,
            self.rect().adjusted(0, 0, 0, -4),
            self._lines,
            self._font,
            self._style,
        )
        painter.end()
