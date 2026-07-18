from __future__ import annotations

import os
import shutil
import sys
from typing import Any

from PySide6.QtCore import QEvent, QObject, QSize, QStringListModel, Qt, QTimer
from PySide6.QtGui import QFont, QIcon, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from project.backend.category_handler import (
    get_categories,
    get_categories_names,
    get_subcategories,
)
from project.backend.nyaasi_handler import search_by_category
from project.backend.torrent_service import TorrentService
from project.gui.styles import (
    COLORS,
    FONT_FAMILY,
    LIMIT_OPTIONS,
    SIDEBAR_W,
    SORT_OPTIONS,
    get_row_bg,
    get_stylesheet,
)
from project.gui.task_manager import TaskManager
from project.gui.types import CONCURRENT_DOWNLOADS
from project.gui.utils import (
    _name_to_key,
    _sub_id_for_name,
    load_search_history,
    load_settings,
    parse_size_mib,
    safe_int,
    save_search_history,
    save_settings,
    truncate,
)


def _resource_path(filename: str) -> str:
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, filename)
    return os.path.join(os.path.dirname(__file__), "..", "..", filename)


class ElidingLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text: str) -> None:
        self._full_text = text
        self._update_elided_text()

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def sizeHint(self) -> QSize:
        return QSize(0, super().sizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self) -> None:
        if not self._full_text:
            super().setText("")
            return
        metrics = self.fontMetrics()
        elided = metrics.elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, self.width()
        )
        super().setText(elided)


class NyaaApp(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowIcon(QIcon(_resource_path("icon.ico")))
        self.settings = load_settings()
        self._dark = self.settings["theme"] == "dark"
        self.active_downloads: dict[int, dict[str, Any]] = {}
        self._pending_magnet: set[str] = set()
        self._existing_download_rows: dict[str, QFrame] = {}
        self._selected_existing_rows: set[str] = set()
        self._selected_active_ids: set[int] = set()
        self._search_task_ids: set[object] = set()

        self.download_counter = 0
        self._search_counter = 0
        self._delete_counter = 0

        self._pending_deletes: dict[object, tuple[str, QFrame | None]] = {}
        self.result_widgets: list[QWidget] = []
        self._last_results: list = []
        self.search_history: list[str] = load_search_history()
        self.sort_ascending = self.settings["sort_ascending"]
        self.categories = get_categories()
        self.category_names = get_categories_names()

        concurrent = int(self.settings.get("max_concurrent_downloads", 2))
        self.torrent_service = TorrentService(active_downloads=concurrent)
        self.tasks = TaskManager(self.torrent_service)
        self.tasks.set_max_concurrent_downloads(concurrent)
        self.tasks.task_result.connect(self._on_task_result)
        self.tasks.task_progress.connect(self._on_task_progress)
        self.tasks.task_error.connect(self._on_task_error)
        self.tasks.task_finished.connect(self._on_task_finished)

        self.setWindowTitle("NyaaTorrent")
        self.resize(1400, 900)
        self.setMinimumSize(1000, 700)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self._build_sidebar()
        main_layout.addWidget(self.sidebar)

        self._build_content()
        main_layout.addWidget(self.content_area, stretch=1)

        self._apply_theme()
        self._navigate_to(0)

    def _normalize_download_name(self, name: str) -> str:
        return name.strip().lower()

    def _remove_existing_row_ref(self, ref: QFrame | str | None) -> None:
        if ref is None:
            return
        if isinstance(ref, str):
            self._existing_download_rows.pop(ref, None)
            self._selected_existing_rows.discard(ref)
        else:
            for key, value in list(self._existing_download_rows.items()):
                if value is ref:
                    self._existing_download_rows.pop(key, None)
                    self._selected_existing_rows.discard(key)
                    break

    def _build_sidebar(self) -> None:
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(SIDEBAR_W)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(0, 16, 0, 16)
        layout.setSpacing(4)

        title = QLabel("NyaaTorrent")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont(FONT_FAMILY, 16, QFont.Weight.Bold)
        title.setFont(font)
        layout.addWidget(title)

        layout.addSpacing(24)

        self.nav_buttons: list[QPushButton] = []
        for idx, label in enumerate(["Main", "Downloads"]):
            btn = QPushButton(label)
            btn.setFlat(True)
            btn.setFixedHeight(42)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            font = QFont(FONT_FAMILY, 12)
            btn.setFont(font)
            btn.setProperty("nav_index", idx)
            btn.clicked.connect(lambda _checked, i=idx: self._navigate_to(i))
            self.nav_buttons.append(btn)
            layout.addWidget(btn)

        layout.addStretch()

        self.theme_btn = QPushButton("Dark mode" if self._dark else "Light mode")
        self.theme_btn.setFlat(True)
        self.theme_btn.setFixedHeight(36)
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self._toggle_theme)
        layout.addWidget(self.theme_btn, alignment=Qt.AlignmentFlag.AlignCenter)

    def _navigate_to(self, index: int) -> None:
        self.stacked.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setProperty("active", i == index)
        self._apply_nav_styles()
        if index == 1:
            self._refresh_downloads_badge()

    def _refresh_downloads_badge(self) -> None:
        count = sum(
            1 for dl in self.active_downloads.values() if not dl.get("completed")
        )
        text = "Downloads" if count == 0 else f"Downloads ({count})"
        self.nav_buttons[1].setText(text)

    def _build_content(self) -> None:
        self.content_area = QWidget()
        layout = QVBoxLayout(self.content_area)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        self.stacked = QStackedWidget()
        self._build_main_page()
        self._build_downloads_page()
        layout.addWidget(self.stacked)

    def _build_main_page(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        ctrl = QFrame()
        ctrl.setObjectName("card")
        ctrl_layout = QHBoxLayout(ctrl)
        ctrl_layout.setContentsMargins(16, 12, 16, 12)
        ctrl_layout.setSpacing(8)

        self.keyword_entry = QLineEdit()
        self.keyword_entry.setFixedHeight(36)
        self.keyword_entry.setPlaceholderText("Search anime, movies, music...")
        self.keyword_entry.returnPressed.connect(self._search)
        self.keyword_entry.installEventFilter(self)

        self._history_model = QStringListModel(self.search_history)
        self._history_completer = QCompleter(self._history_model, self)
        self._history_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._history_completer.setCompletionMode(
            QCompleter.CompletionMode.UnfilteredPopupCompletion
        )
        self._history_completer.activated[str].connect(self._on_history_select)
        self.keyword_entry.setCompleter(self._history_completer)
        ctrl_layout.addWidget(self.keyword_entry, stretch=1)

        self.category_box = QComboBox()
        self.category_box.addItems(list(self.category_names.values()))
        self.category_box.setCurrentText(self.settings["default_category"])
        self.category_box.currentTextChanged.connect(self._update_subcategories)
        self.category_box.setFixedHeight(36)
        ctrl_layout.addWidget(self.category_box)

        self.subcategory_box = QComboBox()
        self.subcategory_box.addItem("All")
        self.subcategory_box.setCurrentText(self.settings["default_subcategory"])
        self.subcategory_box.currentTextChanged.connect(self._on_subcategory_change)
        self.subcategory_box.setFixedHeight(36)
        ctrl_layout.addWidget(self.subcategory_box)
        self._update_subcategories(
            self.settings["default_category"],
            self.settings.get("default_subcategory", ""),
        )

        search_btn = QPushButton("Search")
        search_btn.setFixedHeight(36)
        search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        search_btn.clicked.connect(self._search)
        ctrl_layout.addWidget(search_btn)

        self.limit_box = QComboBox()
        self.limit_box.addItems(LIMIT_OPTIONS)
        self.limit_box.setCurrentText(self.settings["default_limit"])
        self.limit_box.currentTextChanged.connect(self._on_limit_change)
        self.limit_box.setFixedHeight(36)
        self.limit_box.setFixedWidth(70)
        ctrl_layout.addWidget(self.limit_box)

        self.sort_box = QComboBox()
        self.sort_box.addItems(SORT_OPTIONS)
        self.sort_box.setCurrentText(self.settings["default_sort"])
        self.sort_box.currentTextChanged.connect(self._on_sort_change)
        self.sort_box.setFixedHeight(36)
        ctrl_layout.addWidget(self.sort_box)

        self.sort_dir_btn = QPushButton("▼")
        self.sort_dir_btn.setFixedSize(36, 36)
        self.sort_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort_dir_btn.clicked.connect(self._toggle_sort_direction)
        ctrl_layout.addWidget(self.sort_dir_btn)

        layout.addWidget(ctrl)

        header = QHBoxLayout()
        self.results_label = QLabel("Search Results")
        self.results_label.setFont(QFont(FONT_FAMILY, 14, QFont.Weight.Bold))
        header.addWidget(self.results_label)
        self.results_count = QLabel("")
        self.results_count.setFont(QFont(FONT_FAMILY, 11))
        header.addWidget(self.results_count)
        header.addStretch()
        layout.addLayout(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.results_container = QWidget()
        self.results_container.setStyleSheet("background: transparent;")
        self.results_layout = QVBoxLayout(self.results_container)
        self.results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_layout.setSpacing(8)
        self.results_layout.addStretch()
        scroll.setWidget(self.results_container)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        layout.addWidget(scroll, stretch=1)

        self.stacked.addWidget(page)

    def _build_downloads_page(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Downloads")
        title.setFont(QFont(FONT_FAMILY, 16, QFont.Weight.Bold))
        header.addWidget(title)

        self.downloads_page_count = QLabel("(0)")
        self.downloads_page_count.setFont(QFont(FONT_FAMILY, 12))
        header.addWidget(self.downloads_page_count)
        header.addStretch()
        layout.addLayout(header)

        # Save to path
        path_bar = QHBoxLayout()
        path_bar.setSpacing(8)
        path_bar.addWidget(QLabel("Save to"))
        self.path_entry = QLineEdit()
        self.path_entry.setText(
            self.settings.get(
                "download_path", os.path.join(os.path.expanduser("~"), "Downloads")
            )
        )
        self.path_entry.editingFinished.connect(self._save_path)
        path_bar.addWidget(self.path_entry, stretch=1)
        browse_btn = QPushButton("Browse")
        browse_btn.setFixedHeight(36)
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(self._browse)
        path_bar.addWidget(browse_btn)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setFixedHeight(36)
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.clicked.connect(self._refresh_downloads_scan)
        path_bar.addWidget(refresh_btn)

        delete_btn = QPushButton("Delete")
        delete_btn.setFixedHeight(36)
        delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        delete_btn.clicked.connect(self._delete_selected_downloads)
        path_bar.addWidget(delete_btn)

        move_btn = QPushButton("Move Selected")
        move_btn.setFixedHeight(36)
        move_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        move_btn.clicked.connect(self._move_selected_downloads)
        path_bar.addWidget(move_btn)

        cancel_all_btn = QPushButton("Cancel All")
        cancel_all_btn.setFixedHeight(36)
        cancel_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_all_btn.clicked.connect(self._cancel_all_downloads)
        path_bar.addWidget(cancel_all_btn)

        path_bar.addStretch()

        concurrent_lbl = QLabel("Concurrent")
        path_bar.addWidget(concurrent_lbl)

        self.concurrent_box = QComboBox()
        self.concurrent_box.addItems([str(v) for v in CONCURRENT_DOWNLOADS])
        self.concurrent_box.setCurrentText(
            str(int(self.settings.get("max_concurrent_downloads", 2)))
        )
        self.concurrent_box.setFixedWidth(60)
        self.concurrent_box.currentTextChanged.connect(self._on_max_concurrent_change)
        path_bar.addWidget(self.concurrent_box)
        layout.addLayout(path_bar)

        self.downloads_scroll = QScrollArea()
        self.downloads_scroll.setWidgetResizable(True)
        self.downloads_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.downloads_scroll.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )

        self.downloads_container = QWidget()
        self.downloads_container.setStyleSheet("background: transparent;")
        self.downloads_layout = QVBoxLayout(self.downloads_container)
        self.downloads_layout.setContentsMargins(0, 0, 0, 0)
        self.downloads_layout.setSpacing(0)
        self.downloads_layout.addStretch()
        self.downloads_scroll.setWidget(self.downloads_container)
        self.downloads_scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; }"
        )
        layout.addWidget(self.downloads_scroll, stretch=1)

        self.stacked.addWidget(page)
        self._scan_existing_downloads()

    def _scan_existing_downloads(self) -> None:
        path = self.path_entry.text().strip()
        if not path or not os.path.isdir(path):
            return

        try:
            entries = sorted(os.listdir(path))
        except Exception:
            return

        active_names = {
            self._normalize_download_name(dl["name"])
            for dl in self.active_downloads.values()
        }
        pending_delete_names = {
            self._normalize_download_name(name)
            for name, _frame in self._pending_deletes.values()
        }
        existing_row_names = set(self._existing_download_rows.keys())

        existing_norms = {
            self._normalize_download_name(e) for e in entries if not e.startswith(".")
        }

        # Clean up ghost rows whose files were deleted externally
        for norm, frame in list(self._existing_download_rows.items()):
            if norm not in existing_norms:
                self._remove_existing_row_ref(frame)
                self.downloads_layout.removeWidget(frame)
                frame.deleteLater()

        for entry in entries:
            if entry.startswith("."):
                continue

            norm = self._normalize_download_name(entry)

            if norm in active_names:
                continue
            if norm in pending_delete_names:
                continue
            if norm in existing_row_names:
                continue

            self._add_existing_row(entry)

        self._update_downloads_count()

    def _add_existing_row(self, name: str) -> None:
        norm = self._normalize_download_name(name)
        if norm in self._existing_download_rows:
            return

        row = QFrame()
        row.setProperty("row_name", norm)
        row.setProperty("row_kind", "existing")
        row.setFrameShape(QFrame.Shape.NoFrame)
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row.setFixedHeight(68)
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        bg = COLORS["row_dark"] if self._dark else COLORS["row_light"]
        row.setStyleSheet(f"background-color: {bg}; border: none; border-radius: 8px;")

        layout = QHBoxLayout(row)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(10)

        chk = QCheckBox()
        chk.setChecked(norm in self._selected_existing_rows)
        chk.setStyleSheet("background: transparent;")
        chk.stateChanged.connect(
            lambda state, n=norm: self._on_existing_select(n, state)
        )
        layout.addWidget(chk)

        icon = QLabel("FILE")
        icon_bg = "#2A2A3C" if self._dark else "#E2E2E8"
        icon.setStyleSheet(
            f"font-size: 12px; color: #8888A0; background: {icon_bg}; border-radius: 4px;"
        )
        icon.setFixedSize(40, 40)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)

        info = QVBoxLayout()
        info.setSpacing(2)

        title = ElidingLabel(name)
        title.setFont(QFont(FONT_FAMILY, 14, QFont.Weight.Bold))
        title.setStyleSheet("background: transparent;")
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(title)

        meta = QLabel("Complete")
        meta.setStyleSheet(
            f"color: {COLORS['secondary']}; font-size: 13px; background: transparent;"
        )
        info.addWidget(meta)
        layout.addLayout(info, stretch=1)

        prog_bar = QProgressBar()
        prog_bar.setRange(0, 1000)
        prog_bar.setValue(1000)
        prog_bar.setTextVisible(False)
        prog_bar.setFixedSize(180, 8)

        prog_box = QVBoxLayout()
        prog_box.setSpacing(2)
        prog_box.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        prog_box.addWidget(prog_bar)

        pct_lbl = QLabel("100%")
        pct_lbl.setStyleSheet(
            "color: #8888A0; font-size: 13px; background: transparent;"
        )
        pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        prog_box.addWidget(pct_lbl)
        layout.addLayout(prog_box)

        self._existing_download_rows[norm] = row
        self.downloads_layout.insertWidget(self.downloads_layout.count() - 1, row)

    def _on_existing_select(self, norm: str, state: int) -> None:
        if state == Qt.CheckState.Checked.value:
            self._selected_existing_rows.add(norm)
        else:
            self._selected_existing_rows.discard(norm)

    def _on_active_select(self, dl_id: int, state: int) -> None:
        if state == Qt.CheckState.Checked.value:
            self._selected_active_ids.add(dl_id)
        else:
            self._selected_active_ids.discard(dl_id)

    def _move_selected_downloads(self) -> None:
        if not self._selected_existing_rows:
            return

        dst = QFileDialog.getExistingDirectory(
            self, "Select destination folder", self.path_entry.text().strip()
        )
        if not dst:
            return

        src_path = self.path_entry.text().strip()
        if not src_path or not os.path.isdir(src_path):
            src_path = os.path.join(os.path.expanduser("~"), "Downloads")

        moved: list[str] = []
        failed: list[str] = []

        for norm in list(self._selected_existing_rows):
            src = os.path.join(src_path, norm)
            if not os.path.exists(src):
                try:
                    for entry in os.listdir(src_path):
                        if entry.lower() == norm or norm in entry.lower():
                            src = os.path.join(src_path, entry)
                            break
                except Exception:
                    pass
            if not os.path.exists(src):
                failed.append(norm)
                continue
            dst_file = os.path.join(dst, os.path.basename(src))
            if os.path.exists(dst_file):
                failed.append(f"{os.path.basename(src)} already exists in destination")
                continue
            try:
                shutil.move(src, dst)
                moved.append(os.path.basename(src))
                frame = self._existing_download_rows.pop(norm, None)
                if frame:
                    self.downloads_layout.removeWidget(frame)
                    frame.deleteLater()
                self._selected_existing_rows.discard(norm)
            except Exception as exc:
                failed.append(f"{os.path.basename(src)}: {exc}")

        if moved:
            self._update_downloads_count()
        if failed:
            QMessageBox.warning(self, "Move Errors", "\n".join(failed))

    def _apply_theme(self) -> None:
        self.setStyleSheet(get_stylesheet(self._dark))
        sidebar_bg = COLORS["sidebar_dark"] if self._dark else COLORS["sidebar_light"]
        muted = COLORS["muted_dark"] if self._dark else COLORS["muted_light"]
        self.sidebar.setStyleSheet(f"background-color: {sidebar_bg};")
        self.theme_btn.setStyleSheet(f"color: {muted}; background: transparent;")
        self._refresh_downloads_theme()
        self._refresh_results_theme()

    def _refresh_downloads_theme(self) -> None:
        bg = COLORS["row_dark"] if self._dark else COLORS["row_light"]
        icon_bg = "#2A2A3C" if self._dark else "#E2E2E8"
        for i in range(self.downloads_layout.count()):
            item = self.downloads_layout.itemAt(i)
            if not item or not item.widget():
                continue
            row = item.widget()
            row.setStyleSheet(
                f"background-color: {bg}; border: none; border-radius: 8px;"
            )
            for child in row.findChildren(QLabel):
                if child.text() == "FILE":
                    child.setStyleSheet(
                        f"font-size: 10px; color: #8888A0; background: {icon_bg}; border-radius: 4px;"
                    )

    def _refresh_results_theme(self) -> None:
        bg = COLORS["row_dark"] if self._dark else COLORS["row_light"]
        for card in self.result_widgets:
            card.setStyleSheet(
                f"background-color: {bg}; border: none; border-radius: 8px;"
            )

    def _apply_nav_styles(self) -> None:
        for btn in self.nav_buttons:
            btn.setStyleSheet("")
        self.style().unpolish(self)
        self.style().polish(self)

    def _toggle_theme(self) -> None:
        self._dark = not self._dark
        self.settings["theme"] = "dark" if self._dark else "light"
        self.theme_btn.setText("Dark mode" if self._dark else "Light mode")
        self._apply_theme()
        self._apply_nav_styles()
        save_settings(self.settings)

    def _resolve_category(self, cat_name: str) -> tuple[Any, Any]:
        key = _name_to_key(self.category_names, cat_name)
        return key, self.categories[key]

    def _update_subcategories(
        self, category_name: str, preferred_sub: str = ""
    ) -> None:
        _, cat_id = self._resolve_category(category_name)
        subs = get_subcategories(cat_id) or {}
        sub_names = list(subs.values()) or ["All"]

        current_before_clear = preferred_sub or self.subcategory_box.currentText()

        self.subcategory_box.blockSignals(True)
        self.subcategory_box.clear()
        self.subcategory_box.addItems(sub_names)
        self.subcategory_box.setCurrentText(
            current_before_clear if current_before_clear in sub_names else sub_names[0]
        )
        self.subcategory_box.blockSignals(False)

        self.settings.update(
            default_category=category_name,
            default_subcategory=self.subcategory_box.currentText(),
        )
        save_settings(self.settings)

    def _on_limit_change(self, text: str) -> None:
        self.settings["default_limit"] = text
        save_settings(self.settings)

    def _on_max_concurrent_change(self, text: str) -> None:
        try:
            value = int(text)
        except ValueError:
            return
        self.settings["max_concurrent_downloads"] = value
        self.tasks.set_max_concurrent_downloads(value)
        save_settings(self.settings)

    def _on_sort_change(self, text: str) -> None:
        self.settings["default_sort"] = text
        save_settings(self.settings)
        self._re_sort_results()

    def _on_subcategory_change(self, text: str) -> None:
        self.settings["default_subcategory"] = text
        save_settings(self.settings)

    def _toggle_sort_direction(self) -> None:
        self.sort_ascending = not self.sort_ascending
        self.sort_dir_btn.setText("▲" if self.sort_ascending else "▼")
        self.settings["sort_ascending"] = self.sort_ascending
        save_settings(self.settings)
        self._re_sort_results()

    def _search(self) -> None:
        self._clear_results()
        keyword = self.keyword_entry.text().strip()
        cat_name = self.category_box.currentText()
        _, cat_id = self._resolve_category(cat_name)
        sub_id = _sub_id_for_name(cat_id, self.subcategory_box.currentText())
        try:
            limit = int(self.limit_box.currentText())
        except ValueError:
            limit = 20
        if keyword:
            self._add_search_history(keyword)
        self.results_count.setText("Searching...")
        self._search_counter += 1
        task_id = f"search:{self._search_counter}"
        self._search_task_ids.add(task_id)
        self.tasks.submit_search(task_id, cat_id, sub_id, keyword, limit)

    def _add_search_history(self, keyword: str) -> None:
        keyword = keyword.strip()
        if not keyword:
            return
        if keyword in self.search_history:
            self.search_history.remove(keyword)
        self.search_history.insert(0, keyword)
        self.search_history = self.search_history[:20]
        save_search_history(self.search_history)
        self._refresh_search_history_ui()

    def _refresh_search_history_ui(self) -> None:
        if not hasattr(self, "_history_model"):
            return
        self._history_model.setStringList(self.search_history)

    def _on_history_select(self, text: str) -> None:
        if not text:
            return
        self.keyword_entry.setText(text)
        self._search()

    def _clear_search_history(self) -> None:
        self.search_history.clear()
        save_search_history(self.search_history)
        self._refresh_search_history_ui()
        self.keyword_entry.clear()

    def _on_search_error(self, msg: str) -> None:
        self.results_count.setText(f"Error: {msg}")

    def _on_task_result(self, task_type: str, task_id: object, result: object) -> None:
        if task_type == "search":
            self._on_results(result)

        elif task_type == "download":
            dl = self.active_downloads.get(task_id)
            if dl:
                self._pending_magnet.discard(dl.get("magnet", ""))

        elif task_type == "delete":
            info = self._pending_deletes.pop(task_id, None)
            if info:
                _name, frame = info
                if frame:
                    self._remove_existing_row_ref(frame)
                    self.downloads_layout.removeWidget(frame)
                    frame.deleteLater()

                    for dl_id, dl in list(self.active_downloads.items()):
                        if dl.get("frame") is frame:
                            self.active_downloads.pop(dl_id, None)
                            self._selected_active_ids.discard(dl_id)
                            break

                self._update_downloads_count()

    def _on_task_progress(self, task_type: str, task_id: object, payload: dict) -> None:
        if task_type != "download":
            return

        dl_id = task_id
        if dl_id not in self.active_downloads:
            return

        status = payload.get("status")

        if status == "queued":
            self._set_download_status(dl_id, "Queued...", COLORS["warning"])

        elif status == "fetching_metadata":
            self._set_download_status(dl_id, "Fetching metadata...", COLORS["warning"])

        elif status == "downloading":
            pct = payload["progress"]
            info = (
                f"{payload['speed']:.1f} MB/s | {payload['peers']} peers | "
                f"ETA {payload['eta']} | {payload['downloaded']:.1f}/{payload['total']:.1f} MB"
            )
            self._update_download_progress(dl_id, pct, info)

        elif status == "complete":
            self._set_download_status(dl_id, "Complete", COLORS["secondary"])
            self._update_download_progress(dl_id, 100.0, "")

            dl = self.active_downloads.get(dl_id)
            if dl:
                self._pending_magnet.discard(dl.get("magnet", ""))
                dl["completed"] = True

                sb = dl.get("stop_btn")
                if sb:
                    sb.hide()

            self._update_downloads_count()

    def _on_task_error(self, task_type: str, task_id: object, msg: str) -> None:
        if task_type == "search":
            self.results_count.setText(f"Error: {msg}")

        elif task_type == "download":
            dl_id = task_id
            dl = self.active_downloads.get(dl_id)
            if dl:
                self._pending_magnet.discard(dl.get("magnet", ""))

            if dl_id not in self.active_downloads:
                return

            cancelled = "cancelled" in msg.lower()
            if cancelled:
                self._set_download_status(dl_id, "Cancelled", COLORS["danger"])
            else:
                self._set_download_status(
                    dl_id, f"Error: {truncate(msg, 40)}", COLORS["danger"]
                )

            QTimer.singleShot(
                3000 if cancelled else 10000,
                lambda: self._remove_download_item(dl_id),
            )

        elif task_type == "delete":
            info = self._pending_deletes.pop(task_id, None)
            if info:
                name, frame = info
                if frame:
                    self._remove_existing_row_ref(frame)
                    self.downloads_layout.removeWidget(frame)
                    frame.deleteLater()
                    for dl_id, dl in list(self.active_downloads.items()):
                        if dl.get("frame") is frame:
                            self.active_downloads.pop(dl_id, None)
                            self._selected_active_ids.discard(dl_id)
                            break
                    self._update_downloads_count()
                else:
                    QMessageBox.warning(
                        self, "Error", f"Failed to delete '{name}':\n{msg}"
                    )

    def _on_task_finished(self, task_type: str, task_id: object) -> None:
        if task_type == "download":
            dl = self.active_downloads.get(task_id)
            if dl:
                self._pending_magnet.discard(dl.get("magnet", ""))
        elif task_type == "search":
            self._search_task_ids.discard(task_id)

    def _clear_results(self) -> None:
        for w in self.result_widgets:
            self.results_layout.removeWidget(w)
            w.deleteLater()
        self.result_widgets.clear()

    def _sort_results(self, results: list, sort_by: str) -> list:
        reverse = not self.sort_ascending
        if sort_by.startswith("Size"):
            return sorted(
                results,
                key=lambda r: parse_size_mib(getattr(r, "size", "")),
                reverse=reverse,
            )
        if sort_by.startswith("Seeders"):
            return sorted(
                results,
                key=lambda r: safe_int(getattr(r, "seeders", 0)),
                reverse=reverse,
            )
        if sort_by.startswith("Leechers"):
            return sorted(
                results,
                key=lambda r: safe_int(getattr(r, "leechers", 0)),
                reverse=reverse,
            )
        return results

    def _on_results(self, results: list) -> None:
        self._last_results = results
        if not results:
            self.results_count.setText("No results found")
            return
        results = self._sort_results(results, self.sort_box.currentText())
        self.results_count.setText(f"{len(results)} results")
        self._create_result_cards(results)

    def _re_sort_results(self) -> None:
        if not self._last_results:
            return
        self._clear_results()
        results = self._sort_results(self._last_results, self.sort_box.currentText())
        self.results_count.setText(f"{len(results)} results")
        self._create_result_cards(results)

    def _create_result_cards(self, results: list) -> None:
        for r in results:
            card = QFrame()
            card.setObjectName("card")
            card.setFrameShape(QFrame.Shape.NoFrame)
            card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            bg = COLORS["row_dark"] if self._dark else COLORS["row_light"]
            card.setStyleSheet(
                f"background-color: {bg}; border: none; border-radius: 8px;"
            )
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 10, 14, 10)
            layout.setSpacing(6)

            top = QHBoxLayout()
            name_lbl = ElidingLabel(r.name)
            name_lbl.setFont(QFont(FONT_FAMILY, 13, QFont.Weight.Bold))
            name_lbl.setStyleSheet("background: transparent;")
            name_lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            top.addWidget(name_lbl, stretch=1)

            magnet = getattr(r, "magnet", "")
            dl_btn = QPushButton("Download")
            dl_btn.setFixedSize(100, 28)
            dl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dl_btn.setStyleSheet(
                f"QPushButton {{ background-color: {COLORS['secondary']}; color: white; border-radius: 8px; }}"
                f"QPushButton:hover {{ background-color: {COLORS['s_hover']}; }}"
            )
            dl_btn.clicked.connect(
                lambda _checked, m=magnet, n=r.name: self._download(m, n)
            )
            top.addWidget(dl_btn)
            layout.addLayout(top)

            stats = QHBoxLayout()
            stats.setSpacing(6)
            stats.addWidget(
                self._badge(getattr(r, "size", "Unknown"), COLORS["accent"])
            )
            stats.addWidget(
                self._badge(f"S: {getattr(r, 'seeders', 0)}", COLORS["secondary"])
            )
            stats.addWidget(
                self._badge(f"L: {getattr(r, 'leechers', 0)}", COLORS["warning"])
            )
            stats.addStretch()
            layout.addLayout(stats)

            self.result_widgets.append(card)
            self.results_layout.insertWidget(self.results_layout.count() - 1, card)

    def _badge(self, text: str, color: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"background-color: {color}; color: white; border-radius: 6px; padding: 2px 8px; font-size: 12px;"
        )
        lbl.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        return lbl

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Download Folder")
        if folder:
            self.path_entry.setText(folder)
            self._save_path()
            self._refresh_downloads_scan()

    def _save_path(self) -> None:
        path = self.path_entry.text().strip()
        if path and path != self.settings.get("download_path"):
            self.settings["download_path"] = path
            save_settings(self.settings)

    def _refresh_downloads_scan(self) -> None:
        active_frames = {dl["frame"] for dl in self.active_downloads.values()}

        i = 0
        while i < self.downloads_layout.count() - 1:
            item = self.downloads_layout.itemAt(i)
            widget = item.widget() if item else None

            if widget and widget not in active_frames:
                self._remove_existing_row_ref(widget)
                self.downloads_layout.removeWidget(widget)
                widget.deleteLater()
            else:
                i += 1

        self._scan_existing_downloads()

    def _download(self, magnet: str, name: str) -> None:
        if not magnet:
            QMessageBox.warning(
                self, "Error", "No magnet link available for this torrent."
            )
            return
        if magnet in self._pending_magnet:
            return
        if any(dl.get("magnet") == magnet for dl in self.active_downloads.values()):
            return
        path = self.path_entry.text().strip()
        if not path:
            path = os.path.join(os.path.expanduser("~"), "Downloads")
        # Check if file already exists in folder
        try:
            os.makedirs(path, exist_ok=True)
            for entry in os.listdir(path):
                if entry.startswith("."):
                    continue
                if entry.lower() == name.lower() or name.lower() in entry.lower():
                    QMessageBox.information(
                        self,
                        "Already Exists",
                        f"'{entry}' already exists in the download folder.",
                    )
                    return
        except Exception as exc:
            QMessageBox.warning(self, "Error", f"Cannot check folder:\n{exc}")
            return
        self._pending_magnet.add(magnet)
        self._save_path()
        self._start_download(magnet, path, name)

    def _start_download(self, magnet: str, path: str, name: str) -> None:
        self.download_counter += 1
        dl_id = self.download_counter

        item = self._build_download_row(name, dl_id)
        self.downloads_layout.insertWidget(0, item)

        self.active_downloads[dl_id] = {
            "frame": item,
            "meta_label": item.meta_label,
            "progress_bar": item.progress_bar,
            "pct_label": item.pct_label,
            "stop_btn": item.stop_btn,
            "chk": item.chk,
            "name": name,
            "magnet": magnet,
            "completed": False,
        }
        self._refresh_downloads_badge()
        self._update_downloads_count()

        def on_stop() -> None:
            self.tasks.cancel_download(dl_id)
            item.stop_btn.setEnabled(False)
            self._set_download_status(dl_id, "Stopping...", COLORS["danger"])

        item.stop_btn.clicked.connect(on_stop)

        concurrent = int(self.settings.get("max_concurrent_downloads", 2))
        self.torrent_service.set_active_downloads(concurrent)
        self.tasks.set_max_concurrent_downloads(concurrent)

        self.tasks.submit_download(dl_id, magnet, path)

    def _build_download_row(self, name: str, dl_id: int) -> QFrame:
        row = QFrame()
        row.setProperty("row_kind", "active")
        row.setFrameShape(QFrame.Shape.NoFrame)
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row.setFixedHeight(68)
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bg = COLORS["row_dark"] if self._dark else COLORS["row_light"]
        row.setStyleSheet(f"background-color: {bg}; border: none; border-radius: 8px;")

        layout = QHBoxLayout(row)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(10)

        chk = QCheckBox()
        chk.setChecked(dl_id in self._selected_active_ids)
        chk.setStyleSheet("background: transparent;")
        chk.stateChanged.connect(
            lambda state, did=dl_id: self._on_active_select(did, state)
        )
        layout.addWidget(chk)

        icon = QLabel("FILE")
        icon_bg = "#2A2A3C" if self._dark else "#E2E2E8"
        icon.setStyleSheet(
            f"font-size: 12px; color: #8888A0; background: {icon_bg}; border-radius: 4px;"
        )
        icon.setFixedSize(40, 40)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)

        info = QVBoxLayout()
        info.setSpacing(2)
        title = ElidingLabel(name)
        title.setFont(QFont(FONT_FAMILY, 14, QFont.Weight.Bold))
        title.setStyleSheet("background: transparent;")
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(title)

        meta = QLabel("Waiting...")
        meta.setStyleSheet("color: #8888A0; font-size: 13px; background: transparent;")
        info.addWidget(meta)
        layout.addLayout(info, stretch=1)

        prog_box = QVBoxLayout()
        prog_box.setSpacing(2)
        prog_box.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        prog_bar = QProgressBar()
        prog_bar.setRange(0, 1000)
        prog_bar.setValue(0)
        prog_bar.setTextVisible(False)
        prog_bar.setFixedSize(180, 8)
        prog_box.addWidget(prog_bar)

        pct_lbl = QLabel("0%")
        pct_lbl.setStyleSheet(
            "color: #8888A0; font-size: 13px; background: transparent;"
        )
        pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        prog_box.addWidget(pct_lbl)
        layout.addLayout(prog_box)

        stop_btn = QPushButton("Cancel")
        stop_btn.setFixedSize(80, 32)
        stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        stop_btn.setStyleSheet(
            f"QPushButton {{ background-color: {COLORS['danger']}; color: white; border-radius: 6px; font-size: 11px; padding: 2px 8px; }}"
            f"QPushButton:hover {{ background-color: {COLORS['d_hover']}; }}"
        )
        layout.addWidget(stop_btn)

        row.meta_label = meta
        row.progress_bar = prog_bar
        row.pct_label = pct_lbl
        row.stop_btn = stop_btn
        row.chk = chk
        return row

    def _set_download_status(self, dl_id: int, text: str, color: str) -> None:
        dl = self.active_downloads.get(dl_id)
        if dl:
            meta = dl.get("meta_label")
            if meta:
                meta.setText(text)
                meta.setStyleSheet(
                    f"color: {color}; font-size: 13px; background: transparent;"
                )

    def _update_download_progress(self, dl_id: int, pct: float, info: str) -> None:
        dl = self.active_downloads.get(dl_id)
        if not dl:
            return
        bar = dl.get("progress_bar")
        txt = dl.get("pct_label")
        meta = dl.get("meta_label")
        if bar:
            bar.setValue(int(pct * 10))
        if txt:
            txt.setText(f"{pct:.1f}%")
        if meta and info:
            meta.setText(info)
            meta.setStyleSheet(
                f"color: {COLORS['primary']}; font-size: 13px; background: transparent;"
            )

    def _update_downloads_count(self) -> None:
        count = sum(
            1 for dl in self.active_downloads.values() if not dl.get("completed")
        )
        self.downloads_page_count.setText(f"({count})")
        self._refresh_downloads_badge()

    def _remove_download_item(self, dl_id: int) -> None:
        dl = self.active_downloads.pop(dl_id, None)
        if dl:
            frame = dl["frame"]
            self._remove_existing_row_ref(frame)
            self.downloads_layout.removeWidget(frame)
            frame.deleteLater()
        self._selected_active_ids.discard(dl_id)
        self._update_downloads_count()

    def _delete_download(
        self, name: str, frame: QFrame | None = None, skip_confirm: bool = False
    ) -> None:
        path = self.path_entry.text().strip()
        if not path:
            path = os.path.join(os.path.expanduser("~"), "Downloads")
        target = os.path.join(path, name)
        if not skip_confirm:
            reply = QMessageBox.question(
                self,
                "Confirm Delete",
                f"Delete '{name}' from disk?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        actual = target
        if not os.path.exists(actual):
            try:
                for entry in os.listdir(path):
                    if entry.lower() == name.lower() or name.lower() in entry.lower():
                        actual = os.path.join(path, entry)
                        break
            except Exception:
                pass
        if not os.path.exists(actual):
            if frame:
                self._remove_existing_row_ref(frame)
                self.downloads_layout.removeWidget(frame)
                frame.deleteLater()
                self._update_downloads_count()
            else:
                QMessageBox.warning(self, "Not Found", f"File not found:\n{target}")
            return

        self._delete_counter += 1
        del_id = f"delete:{self._delete_counter}"
        self._pending_deletes[del_id] = (name, frame)
        self.tasks.submit_delete(del_id, actual)

    def _delete_selected_downloads(self) -> None:
        existing = [
            (norm, frame)
            for norm, frame in list(self._existing_download_rows.items())
            if norm in self._selected_existing_rows
        ]
        active = [
            (dl_id, dl)
            for dl_id, dl in list(self.active_downloads.items())
            if dl_id in self._selected_active_ids
        ]
        total = len(existing) + len(active)
        if total == 0:
            return

        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Delete {total} selected item(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for norm, frame in existing:
            self._delete_download(norm, frame, skip_confirm=True)
            self._selected_existing_rows.discard(norm)

        for dl_id, dl in active:
            if dl.get("completed"):
                frame = dl.get("frame")
                self._delete_download(dl["name"], frame, skip_confirm=True)
            else:
                self.tasks.cancel_download(dl_id)
                sb = dl.get("stop_btn")
                if sb:
                    sb.setEnabled(False)
                self._set_download_status(dl_id, "Cancelling...", COLORS["danger"])
            self._selected_active_ids.discard(dl_id)

    def _cancel_all_downloads(self) -> None:
        active = [
            dl_id
            for dl_id, dl in list(self.active_downloads.items())
            if not dl.get("completed")
        ]
        if not active:
            return

        for dl_id in active:
            self.tasks.cancel_download(dl_id)
            dl = self.active_downloads.get(dl_id)
            if dl:
                sb = dl.get("stop_btn")
                if sb:
                    sb.setEnabled(False)
                self._set_download_status(dl_id, "Cancelling...", COLORS["danger"])

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.keyword_entry
            and event.type() == QEvent.Type.MouseButtonPress
            and self.search_history
        ):
            QTimer.singleShot(0, self._show_history_popup)
        return super().eventFilter(watched, event)

    def _show_history_popup(self) -> None:
        self._history_completer.setCompletionPrefix("")
        self._history_completer.complete()

    def closeEvent(self, event) -> None:
        self.torrent_service.shutdown()
        self.settings.update(
            theme="dark" if self._dark else "light",
            default_category=self.category_box.currentText(),
            default_subcategory=self.subcategory_box.currentText(),
            default_limit=self.limit_box.currentText(),
            default_sort=self.sort_box.currentText(),
            sort_ascending=self.sort_ascending,
            download_path=self.path_entry.text().strip(),
            max_concurrent_downloads=int(self.concurrent_box.currentText()),
        )
        save_settings(self.settings)
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = NyaaApp()
    window.show()
    sys.exit(app.exec())
