"""Search results by release group: the chip row that filters groups, the
collapsible group sections (a header and the group's cards) and the row
that stands for hidden groups. The grouping itself is backend.grouping."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QContextMenuEvent, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.grouping import Card, ResultGroup
from nyaatorrent.gui.flow_layout import FlowLayout, flow_lines
from nyaatorrent.gui.styles import badge_style, palette
from nyaatorrent.gui.utils import plain_tooltip
from nyaatorrent.gui.widgets import ResultCard, badge

CHIP_H = 28
CHIP_SPACING = 6
MAX_CHIP_LINES = 2  # then a "+N more" menu
CARD_SPACING = 8


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ── Chips ────────────────────────────────────────────────────────────────────


def _chip(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setObjectName("groupChip")
    btn.setCheckable(True)
    btn.setFixedHeight(CHIP_H)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


class GroupChips(QWidget):
    """ "All · N", then one toggle per group in the list's order. Several
    groups can be picked; none picked is "All". Wraps to two lines, the
    rest in a "+N more" menu. Right-click a group: "Hide this group"."""

    selection_changed = Signal(object)  # frozenset of group keys (empty: all)
    hide_requested = Signal(str, str)  # group key, name

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._all = _chip("All")
        self._all.setParent(self)
        self._all.clicked.connect(self._pick_all)
        self._more = QPushButton(self)
        self._more.setObjectName("groupChip")
        self._more.setFixedHeight(CHIP_H)
        self._more.setCursor(Qt.CursorShape.PointingHandCursor)
        self._more.clicked.connect(self._show_more)
        self._more.hide()
        self._chips: list[tuple[ResultGroup, QPushButton]] = []
        self._selected: set[str] = set()
        self._overflow: list[int] = []  # indexes into _chips, in the menu
        self._lines = 1

    @property
    def selected(self) -> frozenset[str]:
        return frozenset(self._selected)

    def set_groups(
        self, groups: list[ResultGroup], total: int, selected: frozenset[str]
    ) -> None:
        for _group, btn in self._chips:
            btn.hide()
            btn.deleteLater()
        self._chips = []
        self._overflow = []
        keys = {g.key for g in groups}
        self._selected = {k for k in selected if k in keys}
        self._all.setText(f"All · {total}")
        for group in groups:
            btn = _chip(f"{group.name} · {group.files}")
            btn.setParent(self)
            btn.setToolTip(
                plain_tooltip(
                    f"{group.seeders:,} seeders in "
                    + _plural(len(group.cards), "release")
                )
            )
            btn.clicked.connect(lambda _c=False, k=group.key: self._toggle(k))
            if group.known:
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, g=group, b=btn: self._chip_menu(g, b, pos)
                )
            btn.show()
            self._chips.append((group, btn))
        self._sync_checks()
        self._place()

    def set_selected(self, selected: frozenset[str]) -> None:
        keys = {g.key for g, _b in self._chips}
        self._selected = {k for k in selected if k in keys}
        self._sync_checks()
        self._place()

    def _sync_checks(self) -> None:
        self._all.setChecked(not self._selected)
        for group, btn in self._chips:
            btn.setChecked(group.key in self._selected)
        self._style_more()

    def _style_more(self) -> None:
        """The menu button looks picked when a group in its menu is."""
        picked = any(
            self._chips[i][0].key in self._selected
            for i in self._overflow
            if i < len(self._chips)
        )
        self._more.setProperty("picked", picked)
        self._more.style().unpolish(self._more)
        self._more.style().polish(self._more)

    def _pick_all(self) -> None:
        self._selected.clear()
        self._sync_checks()
        self.selection_changed.emit(self.selected)

    def _toggle(self, key: str) -> None:
        if key in self._selected:
            self._selected.discard(key)
        else:
            self._selected.add(key)
        self._sync_checks()
        self.selection_changed.emit(self.selected)

    def _chip_menu(self, group: ResultGroup, btn: QPushButton, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(
            "Hide this group", lambda: self.hide_requested.emit(group.key, group.name)
        )
        menu.exec(btn.mapToGlobal(pos))
        menu.deleteLater()

    def _show_more(self) -> None:
        menu = QMenu(self)
        for i in self._overflow:
            group, _btn = self._chips[i]
            action = menu.addAction(f"{group.name} · {group.files}")
            action.setCheckable(True)
            action.setChecked(group.key in self._selected)
            action.triggered.connect(lambda _c=False, k=group.key: self._toggle(k))
        menu.exec(self._more.mapToGlobal(QPoint(0, self._more.height())))
        menu.deleteLater()

    # ── Layout: two wrapped lines at most ─────────────────────────────────────

    def _plan(self, width: int) -> tuple[list[QRect | None], QRect | None, int]:
        """Each chip's place (None: in the menu), the menu button's place and
        the number of lines."""
        buttons = [self._all] + [btn for _g, btn in self._chips]
        sizes = [btn.sizeHint() for btn in buttons]
        sizes = [QSize(s.width(), CHIP_H) for s in sizes]
        lines = flow_lines(sizes, max(1, width), CHIP_SPACING)
        more_rect = None
        if len(lines) > MAX_CHIP_LINES:
            kept = [i for line in lines[: MAX_CHIP_LINES - 1] for i in line]
            self._more.setText(f"+{len(buttons) - len(kept)} more")
            more_w = self._more.sizeHint().width()
            rest = list(range(len(kept), len(buttons)))
            used = 0
            last: list[int] = []
            for i in rest:
                gap = CHIP_SPACING if last else 0
                if used + gap + sizes[i].width() + CHIP_SPACING + more_w > width:
                    break
                last.append(i)
                used += gap + sizes[i].width()
            lines = lines[: MAX_CHIP_LINES - 1] + [last]
            left = len(buttons) - len(kept) - len(last)
            self._more.setText(f"+{left} more")
            more_w = self._more.sizeHint().width()
            y = (MAX_CHIP_LINES - 1) * (CHIP_H + CHIP_SPACING)
            x = used + (CHIP_SPACING if last else 0)
            more_rect = QRect(x, y, more_w, CHIP_H)
        rects: list[QRect | None] = [None] * len(buttons)
        for row, line in enumerate(lines):
            x = 0
            y = row * (CHIP_H + CHIP_SPACING)
            for i in line:
                rects[i] = QRect(x, y, sizes[i].width(), CHIP_H)
                x += sizes[i].width() + CHIP_SPACING
        return rects, more_rect, max(1, len(lines))

    def _place(self) -> None:
        rects, more_rect, lines = self._plan(self.width())
        buttons = [self._all] + [btn for _g, btn in self._chips]
        self._overflow = []
        for i, (btn, rect) in enumerate(zip(buttons, rects, strict=True)):
            if rect is None:
                btn.hide()
                self._overflow.append(i - 1)
            else:
                btn.setGeometry(rect)
                btn.show()
        if more_rect is not None:
            self._more.setGeometry(more_rect)
            self._more.show()
            self._more.raise_()
        else:
            self._more.hide()
        self._style_more()
        if lines != self._lines:
            self._lines = lines
            self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        lines = self._plan(width)[2]
        return lines * CHIP_H + (lines - 1) * CHIP_SPACING

    def sizeHint(self) -> QSize:
        return QSize(400, self.heightForWidth(max(1, self.width())))

    def minimumSizeHint(self) -> QSize:
        return QSize(120, CHIP_H)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place()


# ── Group sections ───────────────────────────────────────────────────────────


class GroupHeader(QFrame):
    """A group's header line: chevron, name, "N releases · M files",
    seeders, leechers, its qualities, a thin rule and "Only this group".
    Click to fold or unfold; right-click to hide the group."""

    toggled = Signal()
    only_requested = Signal()
    hide_requested = Signal()

    def __init__(self, group: ResultGroup, is_open: bool) -> None:
        super().__init__()
        self.setObjectName("groupHeader")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._group = group
        line = QHBoxLayout(self)
        line.setContentsMargins(6, 10, 6, 2)
        line.setSpacing(8)
        self._chevron = QLabel()
        self._chevron.setObjectName("groupChevron")
        self._chevron.setFixedWidth(14)
        line.addWidget(self._chevron)
        name = QLabel(group.name)
        name.setTextFormat(Qt.TextFormat.PlainText)  # from a torrent name
        name.setObjectName("groupName" if group.known else "groupNameMuted")
        line.addWidget(name)
        line.addSpacing(4)

        meta = QWidget()
        meta.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        pills = FlowLayout(meta, h_spacing=8, v_spacing=4)
        releases = _plural(len(group.cards), "release")
        if group.files != len(group.cards):
            releases += f" · {group.files} files"
        self._pills = [
            (badge(releases), "muted"),
            (badge(f"{group.seeders:,} seeders"), "ok"),
            (badge(f"{group.leechers:,} leechers"), "warn"),
        ]
        for label, _color in self._pills:
            pills.addWidget(label)
        if qualities := group.qualities:
            q = QLabel(" / ".join(qualities))
            q.setObjectName("groupMeta")
            pills.addWidget(q)
        line.addWidget(meta)

        rule = QFrame()
        rule.setObjectName("groupRule")
        rule.setFixedHeight(1)
        rule.setMinimumWidth(12)
        rule.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        line.addWidget(rule, 1, Qt.AlignmentFlag.AlignVCenter)
        only = QPushButton("Only this group")
        only.setObjectName("groupLink")
        only.setCursor(Qt.CursorShape.PointingHandCursor)
        only.clicked.connect(lambda: self.only_requested.emit())
        line.addWidget(only)
        self.set_open(is_open)

    def set_open(self, is_open: bool) -> None:
        self._chevron.setText("▼" if is_open else "▶")
        self.setToolTip("Click to hide its releases" if is_open else "Click to show")

    def apply_theme(self, dark: bool) -> None:
        p = palette(dark)
        for label, color in self._pills:
            label.setStyleSheet(badge_style(p[color]))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.toggled.emit()
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = QMenu(self)
        menu.addAction("Only this group", self.only_requested.emit)
        if self._group.known:
            menu.addAction("Hide this group", self.hide_requested.emit)
        menu.exec(event.globalPos())
        menu.deleteLater()


class GroupSection(QWidget):
    """A group's header and its cards. Cards are made the first time the
    section opens."""

    open_changed = Signal(str, bool)  # group key, open
    only_requested = Signal(str)  # group key
    hide_requested = Signal(str, str)  # group key, name

    def __init__(
        self,
        group: ResultGroup,
        make_card: Callable[[Card], ResultCard],
        is_open: bool,
        dark: bool,
    ) -> None:
        super().__init__()
        self.group = group
        self._make_card = make_card
        self._cards: dict[int, ResultCard] = {}  # id(card's best result) -> card
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(CARD_SPACING)
        # Every group has a header, even one of a single release: a card
        # without one reads as part of the group above it
        self.header = GroupHeader(group, is_open)
        self.header.toggled.connect(self.toggle)
        self.header.only_requested.connect(
            lambda: self.only_requested.emit(self.group.key)
        )
        self.header.hide_requested.connect(
            lambda: self.hide_requested.emit(self.group.key, self.group.name)
        )
        self._layout.addWidget(self.header)
        self.header.apply_theme(dark)
        self._open = False
        self.set_open(is_open)

    @property
    def key(self) -> str:
        return self.group.key

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def cards(self) -> list[ResultCard]:
        """The cards made so far, in their order."""
        return [
            self._cards[id(c.best)]
            for c in self.group.cards
            if id(c.best) in self._cards
        ]

    def toggle(self) -> None:
        self.set_open(not self._open)
        self.open_changed.emit(self.key, self._open)

    def set_open(self, is_open: bool) -> None:
        self._open = is_open
        self.header.set_open(is_open)
        if is_open and not self._cards:
            for card in self.group.cards:
                widget = self._make_card(card)
                self._cards[id(card.best)] = widget
                self._layout.addWidget(widget)
        for widget in self._cards.values():
            widget.setVisible(is_open)

    def set_group(self, group: ResultGroup) -> None:
        """The same group in another card order (the sort changed): the made
        cards move, nothing is rebuilt."""
        self.group = group
        cards = self.cards
        for widget in cards:
            self._layout.removeWidget(widget)
        for widget in cards:
            self._layout.addWidget(widget)

    def apply_theme(self, dark: bool) -> None:
        self.header.apply_theme(dark)


class HiddenGroupsRow(QPushButton):
    """ "Hidden groups (n) – show": the groups the user hid, as one row at the
    end of the list. Clicking shows them for this search."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("groupLink")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Show them for this search (Settings unhides them for good)")

    def set_count(self, names: list[str]) -> None:
        self.setText(f"Hidden groups ({len(names)}) – show")
        self.setToolTip(
            plain_tooltip(
                ", ".join(names)
                + "\n\nShow them for this search (Settings unhides them for good)"
            )
        )
