"""Floating widgets shown over the video: on-screen messages and the
auto-hiding control bar used in fullscreen.

Qt draws video in a native window that ordinary child widgets can't be painted
on top of, so (like VLC's fullscreen controller) these are small frameless
top-level windows positioned over the video.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor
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
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(OSD_DURATION_MS)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, over: QWidget) -> None:
        """Show `text` near the top-right corner of the widget `over`."""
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
            if hidden:
                widget.setCursor(Qt.CursorShape.BlankCursor)
            else:
                widget.unsetCursor()
