"""Smooth, gentle mouse-wheel scrolling for every scroll area in the app.

Install once with install_smooth_scrolling(app). Each wheel notch moves a fixed
distance and glides there (easing out); quick notches add up into one glide.
Widgets that use the wheel themselves (dropdowns, sliders, lists in popups)
keep their normal behaviour.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QScrollArea,
    QScrollBar,
    QWidget,
)

PIXELS_PER_NOTCH = 48  # one wheel click (120 angle units)
FRAME_MS = 16  # ~60 fps
EASING = 0.22  # share of the remaining distance covered each frame


class _Glide:
    """The animation state of one scroll bar."""

    def __init__(self, bar: QScrollBar) -> None:
        self.bar = bar
        self.position = float(bar.value())
        self.target = self.position


class SmoothScroller(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._glides: dict[QScrollBar, _Glide] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._step)

    # ── Event filter ──────────────────────────────────────────────────────────

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel or not isinstance(obj, QWidget):
            return False
        wheel: QWheelEvent = event  # type: ignore[assignment]
        if wheel.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False  # Ctrl+wheel is usually zoom; leave it alone
        delta = wheel.angleDelta()
        vertical = abs(delta.y()) >= abs(delta.x())
        amount = delta.y() if vertical else delta.x()
        if amount == 0:
            return False
        bar = self._bar_for(obj, vertical)
        if bar is None:
            return False
        self._glide(bar, -amount / 120 * PIXELS_PER_NOTCH)
        return True

    def _bar_for(self, widget: QWidget, vertical: bool) -> QScrollBar | None:
        """The scroll bar the wheel should move, or None to leave the event."""
        if isinstance(widget, QScrollBar):
            if (widget.orientation() == Qt.Orientation.Vertical) == vertical:
                return widget if widget.maximum() > widget.minimum() else None
            return None
        node: QWidget | None = widget
        while node is not None:
            if isinstance(node, QComboBox | QAbstractSpinBox) or (
                isinstance(node, QAbstractSlider) and not isinstance(node, QScrollBar)
            ):
                return None  # these use the wheel themselves
            if isinstance(node, QScrollArea):
                bar = (
                    node.verticalScrollBar() if vertical else node.horizontalScrollBar()
                )
                policy = (
                    node.verticalScrollBarPolicy()
                    if vertical
                    else node.horizontalScrollBarPolicy()
                )
                # A hidden-scrollbar direction only scrolls sideways rows (whose
                # horizontal bar is hidden too), never vertically
                hidden = policy == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if bar.maximum() > bar.minimum() and (not hidden or not vertical):
                    return bar
                # Nothing to scroll this way here (e.g. a sideways poster row):
                # try the scroll area around it
            elif node.isWindow():
                return None
            node = node.parentWidget()
        return None

    # ── Animation ─────────────────────────────────────────────────────────────

    def _glide(self, bar: QScrollBar, distance: float) -> None:
        glide = self._glides.get(bar)
        if glide is None:
            glide = self._glides[bar] = _Glide(bar)
            bar.destroyed.connect(lambda *_: self._glides.pop(bar, None))
        elif round(glide.position) != bar.value():
            # Moved some other way (dragged, keyboard): start from where it is
            glide.position = glide.target = float(bar.value())
        glide.target = max(
            float(bar.minimum()), min(float(bar.maximum()), glide.target + distance)
        )
        if not self._timer.isActive():
            self._timer.start()

    def _step(self) -> None:
        for bar, glide in list(self._glides.items()):
            try:
                if round(glide.position) != bar.value():
                    # The user grabbed the scroll bar: stop gliding
                    glide.position = glide.target = float(bar.value())
                    continue
                remaining = glide.target - glide.position
                if abs(remaining) < 0.5:
                    glide.position = glide.target
                else:
                    glide.position += remaining * EASING
                bar.setValue(round(glide.position))
            except RuntimeError:  # the bar was deleted
                self._glides.pop(bar, None)
        if all(abs(g.target - g.position) < 0.5 for g in self._glides.values()):
            self._timer.stop()


def install_smooth_scrolling(app: QApplication) -> SmoothScroller:
    scroller = SmoothScroller(app)
    app.installEventFilter(scroller)
    return scroller
