"""Reusable widgets: search result cards and download rows."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.gui.styles import COLORS, FONT_FAMILY, row_style, themed

TRANSPARENT = "background: transparent;"


class ElidingLabel(QLabel):
    """A label that shortens its text with "..." instead of growing the layout."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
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


def badge(text: str, color: str) -> QLabel:
    """A small colored pill, used for size/seeders/leechers."""
    label = QLabel(text)
    label.setStyleSheet(
        f"background-color: {color}; color: white; border-radius: 6px;"
        " padding: 2px 8px; font-size: 12px;"
    )
    label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return label


def _title_label(text: str, size: int) -> ElidingLabel:
    label = ElidingLabel(text)
    label.setFont(QFont(FONT_FAMILY, size, QFont.Weight.Bold))
    label.setStyleSheet(TRANSPARENT)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class ResultCard(QFrame):
    """One search result with a Download button."""

    def __init__(
        self,
        result: SearchResult,
        dark: bool,
        on_download: Callable[[str, str], None],
    ) -> None:
        super().__init__()
        self.setObjectName("card")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.apply_theme(dark)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(_title_label(result.name, 13), stretch=1)

        download_btn = QPushButton("Download")
        download_btn.setFixedSize(100, 28)
        download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        download_btn.setStyleSheet(
            f"QPushButton {{ background-color: {COLORS['secondary']}; color: white;"
            " border-radius: 8px; }"
            f"QPushButton:hover {{ background-color: {COLORS['s_hover']}; }}"
        )
        download_btn.clicked.connect(lambda: on_download(result.magnet, result.name))
        top.addWidget(download_btn)
        layout.addLayout(top)

        stats = QHBoxLayout()
        stats.setSpacing(6)
        stats.addWidget(badge(result.size, COLORS["accent"]))
        stats.addWidget(badge(f"S: {result.seeders}", COLORS["secondary"]))
        stats.addWidget(badge(f"L: {result.leechers}", COLORS["warning"]))
        stats.addStretch()
        layout.addLayout(stats)

    def apply_theme(self, dark: bool) -> None:
        self.setStyleSheet(row_style(dark))


class DownloadRow(QFrame):
    """A row in the Downloads list.

    Used both for downloads in progress (with a Cancel button) and for files
    that already exist in the download folder (shown as complete).
    """

    def __init__(self, name: str, dark: bool, in_progress: bool) -> None:
        super().__init__()
        # The file/folder name as it appears on disk (may be updated once the
        # torrent's metadata is known).
        self.real_name = name
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(68)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(10)

        self.checkbox = QCheckBox()
        self.checkbox.setStyleSheet(TRANSPARENT)
        layout.addWidget(self.checkbox)

        self._icon = QLabel("FILE")
        self._icon.setFixedSize(40, 40)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._icon)

        info = QVBoxLayout()
        info.setSpacing(2)
        info.addWidget(_title_label(name, 14))
        self.status_label = QLabel()
        info.addWidget(self.status_label)
        layout.addLayout(info, stretch=1)

        progress_box = QVBoxLayout()
        progress_box.setSpacing(2)
        progress_box.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedSize(180, 8)
        progress_box.addWidget(self.progress_bar)

        self.percent_label = QLabel()
        self.percent_label.setStyleSheet(
            f"color: {COLORS['muted_dark']}; font-size: 13px; {TRANSPARENT}"
        )
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        progress_box.addWidget(self.percent_label)
        layout.addLayout(progress_box)

        self.cancel_button: QPushButton | None = None
        if in_progress:
            self.cancel_button = QPushButton("Cancel")
            self.cancel_button.setFixedSize(80, 32)
            self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.cancel_button.setStyleSheet(
                f"QPushButton {{ background-color: {COLORS['danger']}; color: white;"
                " border-radius: 6px; font-size: 11px; padding: 2px 8px; }"
                f"QPushButton:hover {{ background-color: {COLORS['d_hover']}; }}"
            )
            layout.addWidget(self.cancel_button)
            self.set_status("Waiting...", COLORS["muted_dark"])
            self.set_progress(0.0)
        else:
            self.mark_complete()

        self.apply_theme(dark)

    @property
    def is_selected(self) -> bool:
        return self.checkbox.isChecked()

    def set_status(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"color: {color}; font-size: 13px; {TRANSPARENT}"
        )

    def set_progress(self, percent: float, info: str = "") -> None:
        self.progress_bar.setValue(int(percent * 10))
        self.percent_label.setText(f"{percent:.1f}%")
        if info:
            self.set_status(info, COLORS["primary"])

    def mark_complete(self) -> None:
        self.set_progress(100.0)
        self.set_status("Complete", COLORS["secondary"])
        if self.cancel_button:
            self.cancel_button.hide()

    def apply_theme(self, dark: bool) -> None:
        self.setStyleSheet(row_style(dark))
        self._icon.setStyleSheet(
            f"font-size: 12px; color: {COLORS['muted_dark']};"
            f" background: {themed('icon_bg', dark)}; border-radius: 4px;"
        )
