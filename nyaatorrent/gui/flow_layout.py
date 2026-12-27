"""A layout that wraps its items onto more lines when they don't fit, like
words in a paragraph: badges and chips at the window's minimum width."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QWidget, QWidgetItem


def flow_lines(sizes: list[QSize], width: int, h_spacing: int) -> list[list[int]]:
    """Indexes of `sizes` per line, lines filled left to right within
    `width` (an item wider than a line gets a line of its own)."""
    lines: list[list[int]] = []
    used = 0
    for i, size in enumerate(sizes):
        if lines and used + h_spacing + size.width() <= width:
            lines[-1].append(i)
            used += h_spacing + size.width()
        else:
            lines.append([i])
            used = size.width()
    return lines


class FlowLayout(QLayout):
    """Items left to right, wrapping to a new line when the width runs out;
    each line's items are centred vertically. Hidden widgets take no room."""

    def __init__(
        self, parent: QWidget | None = None, h_spacing: int = 6, v_spacing: int = 6
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def insertWidget(self, index: int, widget: QWidget) -> None:
        self.addChildWidget(widget)
        if index < 0 or index > len(self._items):
            index = len(self._items)
        self._items.insert(index, QWidgetItem(widget))
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), place=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, place=True)

    def sizeHint(self) -> QSize:
        # One line of everything: what it would like
        shown = self._shown()
        m = self.contentsMargins()
        width = sum(i.sizeHint().width() for i in shown)
        width += self._h * max(0, len(shown) - 1)
        height = max((i.sizeHint().height() for i in shown), default=0)
        return QSize(width + m.left() + m.right(), height + m.top() + m.bottom())

    def minimumSize(self) -> QSize:
        # As narrow as its widest item: the rest wraps
        size = QSize()
        for item in self._shown():
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _shown(self) -> list[QLayoutItem]:
        return [item for item in self._items if not item.isEmpty()]

    def _arrange(self, rect: QRect, place: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        shown = self._shown()
        sizes = [item.sizeHint() for item in shown]
        y = area.y()
        for line in flow_lines(sizes, area.width(), self._h):
            height = max(sizes[i].height() for i in line)
            x = area.x()
            for i in line:
                size = sizes[i]
                if place:
                    top = y + (height - size.height()) // 2
                    shown[i].setGeometry(QRect(QPoint(x, top), size))
                x += size.width() + self._h
            y += height + self._v
        if shown:
            y -= self._v
        return y - rect.y() + m.bottom()
