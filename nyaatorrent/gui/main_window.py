"""The main application window: a search page and a downloads page."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QStringListModel, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend import categories
from nyaatorrent.backend.library import Library, is_finished
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.torrent_service import TorrentService
from nyaatorrent.gui.easter_egg import EasterEggController
from nyaatorrent.gui.home_page import HomePage
from nyaatorrent.gui.settings import (
    AUDIO_LANGUAGE_OPTIONS,
    BUFFER_SIZE_OPTIONS,
    CACHE_SIZE_OPTIONS,
    CONCURRENT_DOWNLOAD_OPTIONS,
    DEFAULT_DOWNLOAD_DIR,
    LIMIT_OPTIONS,
    READ_AHEAD_OPTIONS,
    SEARCH_HISTORY_LIMIT,
    SORT_OPTIONS,
    SUBTITLE_LANGUAGE_OPTIONS,
    buffer_bytes,
    cache_limit_bytes,
    load_search_history,
    load_settings,
    read_ahead_seconds,
    save_search_history,
    save_settings,
)
from nyaatorrent.gui.styles import (
    SIDEBAR_W,
    SkyBackground,
    get_stylesheet,
    moon_icon,
    moon_pixmap,
    palette,
    sun_icon,
)
from nyaatorrent.gui.task_manager import TaskManager
from nyaatorrent.gui.utils import format_time, parse_size_mib, safe_int, truncate
from nyaatorrent.gui.widgets import DownloadRow, ResultCard
from nyaatorrent.streaming.cache import cache_usage, mark_used, prune_cache
from nyaatorrent.streaming.engine import StreamSession
from nyaatorrent.streaming.local import LocalSource, has_videos
from nyaatorrent.streaming.player import STREAM_CACHE_DIR, PlayerView
from nyaatorrent.streaming.server import StreamServer

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

CONTENT_MARGINS = (34, 28, 34, 24)

HOME_PAGE = 0
SEARCH_PAGE = 1
FAVORITES_PAGE = 2
DOWNLOADS_PAGE = 3
SETTINGS_PAGE = 4
PLAYER_PAGE = 5

SORT_KEYS: dict[str, Callable[[SearchResult], float]] = {
    "Size": lambda r: parse_size_mib(r.size),
    "Seeders": lambda r: safe_int(r.seeders),
    "Leechers": lambda r: safe_int(r.leechers),
}


def _normalize(name: str) -> str:
    """Key used to compare file names case-insensitively (as Windows does)."""
    return name.strip().lower()


@dataclass
class ActiveDownload:
    """A download started in this session."""

    row: DownloadRow
    name: str
    magnet: str
    completed: bool = False
    path: str | None = None  # where the files ended up, known once complete


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self._dark = self.settings["theme"] == "dark"
        self.sort_ascending = bool(self.settings["sort_ascending"])
        self.search_history = load_search_history()
        self.library = Library()  # favorites and last-watched episodes
        self._favorite_cards: list[ResultCard] = []

        # Search state
        self._last_results: list[SearchResult] = []
        self._result_cards: list[ResultCard] = []
        self._latest_search_id: str | None = None
        self._search_counter = 0

        # Download state
        self.active_downloads: dict[int, ActiveDownload] = {}
        self._download_counter = 0
        # Rows for files already in the download folder, keyed by _normalize(name)
        self._existing_rows: dict[str, DownloadRow] = {}
        # Background deletes in progress: task id -> (path, row)
        self._pending_deletes: dict[str, tuple[str, DownloadRow | None]] = {}
        self._delete_counter = 0

        # Streaming ("Watch"): the local server starts on first use
        self._stream_server: StreamServer | None = None
        self._player: PlayerView | None = None
        self._was_maximized = False  # window state to restore after fullscreen

        concurrent = int(self.settings["max_concurrent_downloads"])
        self.torrent_service = TorrentService(active_downloads=concurrent)
        self.tasks = TaskManager(self.torrent_service)
        self.tasks.set_max_concurrent_downloads(concurrent)
        self.tasks.task_result.connect(self._on_task_result)
        self.tasks.task_progress.connect(self._on_task_progress)
        self.tasks.task_error.connect(self._on_task_error)

        self.setWindowTitle("NyaaTorrent")
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "icon.ico")))
        self.resize(1400, 900)
        self.setMinimumSize(1000, 700)

        # The painted night sky sits behind every page
        self.sky = SkyBackground(self._dark)
        central = self.sky
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addWidget(self._build_content(), stretch=1)

        self._apply_theme()
        self._navigate_to(HOME_PAGE)
        self._scan_download_folder()
        self._prune_stream_cache()  # leftovers from last time, if over the limit

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_sidebar(self) -> QWidget:
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.sidebar.setFixedWidth(SIDEBAR_W)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(14, 26, 14, 20)
        layout.setSpacing(6)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        brand.addStretch()
        self.brand_moon = QLabel()
        brand.addWidget(self.brand_moon)
        self._easter_egg = EasterEggController(self.brand_moon, self.sky)
        title = QLabel("NyaaTorrent")
        title.setObjectName("brand")
        brand.addWidget(title)
        brand.addStretch()
        layout.addLayout(brand)
        layout.addSpacing(30)

        self.nav_buttons: list[QPushButton] = []
        pages = ["Home", "Search", "Favorites", "Downloads", "Settings", "▶ Player"]
        for index, label in enumerate(pages):
            btn = QPushButton(label)
            btn.setObjectName("nav")
            btn.setFixedHeight(44)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked, i=index: self._navigate_to(i))
            self.nav_buttons.append(btn)
            layout.addWidget(btn)
        self.nav_buttons[PLAYER_PAGE].hide()  # shown while something is playing

        layout.addStretch()

        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("themeToggle")
        self.theme_btn.setFixedHeight(32)
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self._toggle_theme)
        layout.addWidget(self.theme_btn, alignment=Qt.AlignmentFlag.AlignCenter)
        return self.sidebar

    def _build_content(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(*CONTENT_MARGINS)
        layout.setSpacing(16)
        self.content_layout = layout

        self.stacked = QStackedWidget()
        self.home_page = HomePage()
        self.home_page.search_requested.connect(self._search_for)
        self.stacked.addWidget(self.home_page)
        self.stacked.addWidget(self._build_search_page())
        self.stacked.addWidget(self._build_favorites_page())
        self.stacked.addWidget(self._build_downloads_page())
        self.stacked.addWidget(self._build_settings_page())
        self.player_page = QWidget()  # holds the PlayerView while watching
        self.player_layout = QVBoxLayout(self.player_page)
        self.player_layout.setContentsMargins(0, 0, 0, 0)
        self.stacked.addWidget(self.player_page)
        layout.addWidget(self.stacked)
        return content

    def _build_search_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        title = QLabel("Search")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        controls = QFrame()
        controls.setObjectName("card")
        bar = QHBoxLayout(controls)
        bar.setContentsMargins(14, 12, 14, 12)
        bar.setSpacing(8)

        self.keyword_entry = QLineEdit()
        self.keyword_entry.setObjectName("search")
        self.keyword_entry.setFixedHeight(40)
        self.keyword_entry.setPlaceholderText("Search anime, movies, music...")
        self.keyword_entry.returnPressed.connect(self._search)
        self.keyword_entry.installEventFilter(self)  # show history on click
        self._history_model = QStringListModel(self.search_history)
        self._history_completer = QCompleter(self._history_model, self)
        self._history_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._history_completer.setCompletionMode(
            QCompleter.CompletionMode.UnfilteredPopupCompletion
        )
        self._history_completer.activated[str].connect(self._on_history_select)
        self.keyword_entry.setCompleter(self._history_completer)
        bar.addWidget(self.keyword_entry, stretch=1)

        self.category_box = self._combo(
            categories.category_names(),
            self.settings["default_category"],
            self._on_category_change,
        )
        bar.addWidget(self.category_box)

        self.subcategory_box = self._combo([], "", self._on_subcategory_change)
        self._fill_subcategories(self.settings["default_subcategory"])
        bar.addWidget(self.subcategory_box)

        bar.addWidget(self._button("Search", self._search, "primary"))

        self.limit_box = self._combo(
            LIMIT_OPTIONS,
            self.settings["default_limit"],
            self._on_limit_change,
            width=70,
        )
        bar.addWidget(self.limit_box)

        self.sort_box = self._combo(
            SORT_OPTIONS, self.settings["default_sort"], self._on_sort_change
        )
        bar.addWidget(self.sort_box)

        self.sort_dir_btn = QPushButton("▲" if self.sort_ascending else "▼")
        self.sort_dir_btn.setFixedSize(40, 40)
        self.sort_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort_dir_btn.clicked.connect(self._toggle_sort_direction)
        bar.addWidget(self.sort_dir_btn)
        layout.addWidget(controls)

        header = QHBoxLayout()
        results_title = QLabel("Search Results")
        results_title.setObjectName("sectionTitle")
        header.addWidget(results_title)
        self.results_count = QLabel("")
        self.results_count.setObjectName("count")
        header.addWidget(self.results_count)
        header.addStretch()
        layout.addLayout(header)

        scroll, self.results_layout = self._scroll_list(spacing=8)
        layout.addWidget(scroll, stretch=1)
        return page

    def _build_favorites_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Favorites")
        title.setObjectName("pageTitle")
        header.addWidget(title)
        self.favorites_count = QLabel("")
        self.favorites_count.setObjectName("count")
        header.addWidget(self.favorites_count)
        header.addStretch()
        layout.addLayout(header)

        self.favorites_empty = QLabel(
            "No favorites yet. Press the heart on a search result to add it here."
        )
        self.favorites_empty.setObjectName("hint")
        layout.addWidget(self.favorites_empty)

        scroll, self.favorites_layout = self._scroll_list(spacing=8)
        layout.addWidget(scroll, stretch=1)
        return page

    def _build_downloads_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Downloads")
        title.setObjectName("pageTitle")
        header.addWidget(title)
        self.downloads_page_count = QLabel("(0)")
        self.downloads_page_count.setObjectName("count")
        header.addWidget(self.downloads_page_count)
        header.addStretch()
        layout.addLayout(header)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Save to"))
        self.path_entry = QLineEdit(self.settings["download_path"])
        self.path_entry.setFixedHeight(40)
        self.path_entry.editingFinished.connect(self._on_download_dir_edited)
        bar.addWidget(self.path_entry, stretch=1)
        bar.addWidget(self._button("Browse", self._browse_download_dir))
        bar.addWidget(self._button("Refresh", self._scan_download_folder))
        bar.addWidget(self._button("Delete", self._delete_selected, "danger"))
        bar.addWidget(self._button("Move Selected", self._move_selected))
        bar.addWidget(self._button("Cancel All", self._cancel_all_downloads))
        bar.addStretch()
        bar.addWidget(QLabel("Concurrent"))
        self.concurrent_box = self._combo(
            [str(n) for n in CONCURRENT_DOWNLOAD_OPTIONS],
            str(self.settings["max_concurrent_downloads"]),
            self._on_max_concurrent_change,
            width=60,
        )
        bar.addWidget(self.concurrent_box)
        layout.addLayout(bar)

        scroll, self.downloads_layout = self._scroll_list(spacing=10)
        layout.addWidget(scroll, stretch=1)
        return page

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        title = QLabel("Settings")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        card = QFrame()
        card.setObjectName("card")
        form = QFormLayout(card)
        form.setContentsMargins(22, 18, 22, 18)
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(14)
        form.setLabelAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        section = QLabel("Player")
        section.setObjectName("sectionTitle")
        form.addRow(section)
        self.audio_language_box = self._combo(
            AUDIO_LANGUAGE_OPTIONS,
            self.settings["audio_language"],
            partial(self._on_track_language_change, "audio_language"),
            width=220,
        )
        form.addRow("Default audio", self.audio_language_box)
        self.subtitle_language_box = self._combo(
            SUBTITLE_LANGUAGE_OPTIONS,
            self.settings["subtitle_language"],
            partial(self._on_track_language_change, "subtitle_language"),
            width=220,
        )
        form.addRow("Default subtitles", self.subtitle_language_box)
        hint = QLabel(
            "Used when an episode starts. If a file has no track in that "
            "language, its own default is used. Full subtitles are preferred "
            'over "Signs & Songs" tracks.'
        )
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        form.addRow(hint)

        streaming = QLabel("Streaming")
        streaming.setObjectName("sectionTitle")
        form.addRow(streaming)
        self.buffer_box = self._combo(
            BUFFER_SIZE_OPTIONS,
            self.settings["buffer_size"],
            partial(self._save_setting, "buffer_size"),
            width=220,
        )
        form.addRow("Buffer before playback", self.buffer_box)
        self.read_ahead_box = self._combo(
            list(READ_AHEAD_OPTIONS),
            self.settings["read_ahead"],
            partial(self._save_setting, "read_ahead"),
            width=220,
        )
        form.addRow("Download ahead while playing", self.read_ahead_box)
        self.cache_box = self._combo(
            list(CACHE_SIZE_OPTIONS),
            self.settings["cache_size"],
            self._on_cache_size_change,
            width=220,
        )
        form.addRow("Keep watched episodes", self.cache_box)
        cache_row = QHBoxLayout()
        cache_row.setSpacing(12)
        clear_cache = self._button("Clear cache", self._clear_stream_cache)
        clear_cache.setFixedWidth(140)
        cache_row.addWidget(clear_cache)
        self.cache_usage_label = QLabel()
        self.cache_usage_label.setObjectName("hint")
        cache_row.addWidget(self.cache_usage_label)
        cache_row.addStretch()
        form.addRow("Stream cache", cache_row)
        buffer_hint = QLabel(
            "Buffer: how much of an episode downloads before it starts. Bigger "
            "starts later but stutters less on slow torrents.\n"
            "Download ahead: how much video keeps downloading past where you "
            "are, turned into MB from each episode's bitrate.\n"
            "Keep watched episodes: instead of deleting a stream when you stop, "
            "keep recent ones on disk so rewatching or resuming starts "
            "instantly. The oldest are removed first.\n"
            "Changes apply the next time you press Watch."
        )
        buffer_hint.setWordWrap(True)
        buffer_hint.setObjectName("hint")
        form.addRow(buffer_hint)
        layout.addWidget(card)
        layout.addStretch()
        return page

    @staticmethod
    def _button(
        text: str, on_click: Callable[[], None], variant: str = ""
    ) -> QPushButton:
        """A toolbar button; variant is "primary", "danger" or "" (glass)."""
        btn = QPushButton(text)
        btn.setObjectName(variant)
        btn.setFixedHeight(40)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(on_click)
        return btn

    @staticmethod
    def _combo(
        items: list[str],
        current: str,
        on_change: Callable[[str], None],
        width: int | None = None,
    ) -> QComboBox:
        box = QComboBox()
        box.addItems(items)
        box.setCurrentText(current)
        box.setFixedHeight(40)
        if width:
            box.setFixedWidth(width)
        box.currentTextChanged.connect(on_change)  # after setCurrentText on purpose
        return box

    @staticmethod
    def _scroll_list(spacing: int) -> tuple[QScrollArea, QVBoxLayout]:
        """A vertical scrolling list. Rows go before the trailing stretch."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(spacing)
        layout.addStretch()  # keeps rows packed at the top

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        scroll.setWidget(container)
        return scroll, layout

    # ── Navigation and theme ──────────────────────────────────────────────────

    def _navigate_to(self, index: int) -> None:
        if index == HOME_PAGE:
            self.home_page.load_once()
        if index == SETTINGS_PAGE:
            self._update_cache_usage()
        if index == FAVORITES_PAGE:
            self._refresh_favorites()  # picks up new favorites and progress
        self.stacked.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setProperty("active", i == index)
        self._refresh_nav_styles()

    def _refresh_nav_styles(self) -> None:
        # Qt only re-evaluates [active="true"] selectors after a re-polish
        for btn in self.nav_buttons:
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _toggle_theme(self) -> None:
        self._dark = not self._dark
        self._save_setting("theme", "dark" if self._dark else "light")
        self._apply_theme()

    def _apply_theme(self) -> None:
        p = palette(self._dark)
        self.setStyleSheet(get_stylesheet(self._dark))
        self.sky.set_dark(self._dark)
        self.brand_moon.setPixmap(moon_pixmap(p["moon"], 22))
        # The toggle shows the theme you switch to
        self.theme_btn.setText("  Dawn" if self._dark else "  Night")
        self.theme_btn.setIcon(
            sun_icon(p["moon"], 16) if self._dark else moon_icon(p["primary"], 16)
        )
        for card in self._result_cards + self._favorite_cards:
            card.apply_theme(self._dark)
        self._refresh_nav_styles()

    # ── Settings ──────────────────────────────────────────────────────────────

    def _save_setting(self, key: str, value: object) -> None:
        self.settings[key] = value
        save_settings(self.settings)

    # ── Stream cache ──────────────────────────────────────────────────────────

    def _active_cache_entries(self) -> set[str]:
        entry = self._player.cache_entry() if self._player else None
        return {entry} if entry else set()

    def _prune_stream_cache(self) -> None:
        """Keep the stream cache within the chosen size (never touching what's
        playing)."""
        limit = cache_limit_bytes(self.settings["cache_size"])
        prune_cache(STREAM_CACHE_DIR, limit, keep=self._active_cache_entries())
        self._update_cache_usage()

    def _clear_stream_cache(self) -> None:
        prune_cache(STREAM_CACHE_DIR, 0, keep=self._active_cache_entries())
        self._update_cache_usage()

    def _update_cache_usage(self) -> None:
        used = cache_usage(STREAM_CACHE_DIR)
        limit = cache_limit_bytes(self.settings["cache_size"])
        text = f"{used / 1024**3:.2f} GB used"
        if limit:
            text += f" of {limit // 1024**3} GB"
        self.cache_usage_label.setText(text)

    def _on_cache_size_change(self, value: str) -> None:
        self._save_setting("cache_size", value)
        self._prune_stream_cache()

    def _on_track_language_change(self, key: str, value: str) -> None:
        self._save_setting(key, value)
        if self._player is not None:
            self._player.apply_track_preferences()

    def _selected_category_id(self) -> int:
        return categories.category_id(self.category_box.currentText())

    def _fill_subcategories(self, preferred: str = "") -> None:
        names = categories.subcategory_names(self._selected_category_id()) or ["All"]
        current = preferred or self.subcategory_box.currentText()
        self.subcategory_box.blockSignals(True)
        self.subcategory_box.clear()
        self.subcategory_box.addItems(names)
        self.subcategory_box.setCurrentText(current if current in names else names[0])
        self.subcategory_box.blockSignals(False)

    def _on_category_change(self, name: str) -> None:
        self._fill_subcategories()
        self.settings["default_category"] = name
        self._save_setting("default_subcategory", self.subcategory_box.currentText())

    def _on_subcategory_change(self, name: str) -> None:
        self._save_setting("default_subcategory", name)

    def _on_limit_change(self, text: str) -> None:
        self._save_setting("default_limit", text)

    def _on_sort_change(self, text: str) -> None:
        self._save_setting("default_sort", text)
        self._render_results()

    def _toggle_sort_direction(self) -> None:
        self.sort_ascending = not self.sort_ascending
        self.sort_dir_btn.setText("▲" if self.sort_ascending else "▼")
        self._save_setting("sort_ascending", self.sort_ascending)
        self._render_results()

    def _on_max_concurrent_change(self, text: str) -> None:
        value = safe_int(text)
        if value > 0:
            self.tasks.set_max_concurrent_downloads(value)
            self._save_setting("max_concurrent_downloads", value)

    # ── Search ────────────────────────────────────────────────────────────────

    def _search_for(self, keyword: str) -> None:
        """Search nyaa's Anime category for `keyword` (from the home page)."""
        self.keyword_entry.setText(keyword)
        self.category_box.setCurrentText("Anime")
        self._navigate_to(SEARCH_PAGE)
        self._search()

    def _search(self) -> None:
        keyword = self.keyword_entry.text().strip()
        category = self._selected_category_id()
        subcategory = categories.subcategory_id(
            category, self.subcategory_box.currentText()
        )
        limit = safe_int(self.limit_box.currentText()) or 20
        if keyword:
            self._add_search_history(keyword)

        self._last_results = []
        self._clear_results()
        self.results_count.setText("Searching...")
        self._search_counter += 1
        self._latest_search_id = f"search:{self._search_counter}"
        self.tasks.submit_search(
            self._latest_search_id, category, subcategory, keyword, limit
        )

    def _show_results(self, results: list[SearchResult]) -> None:
        self._last_results = results
        if results:
            self._render_results()
        else:
            self._clear_results()
            self.results_count.setText("No results found")

    def _render_results(self) -> None:
        """(Re)draw the last results using the current sort settings."""
        if not self._last_results:
            return
        self._clear_results()
        results = self._sorted_results(self._last_results)
        self.results_count.setText(f"{len(results)} results")
        for result in results:
            card = self._make_card(result)
            self._result_cards.append(card)
            self.results_layout.insertWidget(self.results_layout.count() - 1, card)

    def _sorted_results(self, results: list[SearchResult]) -> list[SearchResult]:
        key = SORT_KEYS.get(self.sort_box.currentText())
        if key is None:  # "Default": keep Nyaa's order
            return list(results)
        return sorted(results, key=key, reverse=not self.sort_ascending)

    def _clear_results(self) -> None:
        for card in self._result_cards:
            self.results_layout.removeWidget(card)
            card.deleteLater()
        self._result_cards.clear()

    def _add_search_history(self, keyword: str) -> None:
        if keyword in self.search_history:
            self.search_history.remove(keyword)
        self.search_history.insert(0, keyword)
        del self.search_history[SEARCH_HISTORY_LIMIT:]
        save_search_history(self.search_history)
        self._history_model.setStringList(self.search_history)

    def _on_history_select(self, text: str) -> None:
        if text:
            self.keyword_entry.setText(text)
            self._search()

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

    # ── Favorites and watch progress ──────────────────────────────────────────

    def _make_card(self, result: SearchResult) -> ResultCard:
        card = ResultCard(
            result,
            self._dark,
            self._download,
            self._watch,
            self._toggle_favorite,
            is_favorite=self.library.is_favorite(result.magnet),
            info=self._watch_info(result.magnet),
            details=True,
        )
        card.expanded.connect(self._on_card_expanded)
        return card

    def _on_card_expanded(self, card: ResultCard) -> None:
        """One open card at a time: fold the others in the same list."""
        for other in self._result_cards + self._favorite_cards:
            if other is not card and other.is_expanded:
                other.collapse_details()

    def _watch_info(self, magnet: str) -> str:
        progress = self.library.last_watched(magnet)
        if not progress:
            return ""
        if is_finished(progress):
            return f"Watched: {progress['episode_name']}"
        position = format_time(progress["position"])
        return f"Last watched: {progress['episode_name']} at {position}"

    def _toggle_favorite(self, card: ResultCard) -> None:
        magnet = card.result.magnet
        if card.is_favorite:
            self.library.remove_favorite(magnet)
        else:
            self.library.add_favorite(card.result)
        favorite = not card.is_favorite
        # Keep the same torrent's heart in sync on both pages
        for other in self._result_cards + self._favorite_cards:
            if other.result.magnet == magnet:
                other.set_favorite(favorite)
        if self.stacked.currentIndex() == FAVORITES_PAGE:
            self._refresh_favorites()

    def _refresh_favorites(self) -> None:
        for card in self._favorite_cards:
            self.favorites_layout.removeWidget(card)
            card.deleteLater()
        self._favorite_cards.clear()
        favorites = self.library.favorites()
        for result in favorites:
            card = self._make_card(result)
            self._favorite_cards.append(card)
            self.favorites_layout.insertWidget(self.favorites_layout.count() - 1, card)
        self.favorites_count.setText(f"({len(favorites)})" if favorites else "")
        self.favorites_empty.setVisible(not favorites)

    # ── Downloads ─────────────────────────────────────────────────────────────

    def _download(self, magnet: str, name: str) -> None:
        if not magnet:
            QMessageBox.warning(
                self, "Error", "No magnet link available for this torrent."
            )
            return
        if any(dl.magnet == magnet for dl in self.active_downloads.values()):
            return

        folder = self._download_dir()
        try:
            os.makedirs(folder, exist_ok=True)
            existing = self._find_in_folder(folder, name)
        except OSError as exc:
            QMessageBox.warning(self, "Error", f"Cannot check folder:\n{exc}")
            return
        if existing:
            QMessageBox.information(
                self,
                "Already Exists",
                f"'{existing}' already exists in the download folder.",
            )
            return

        self._save_download_dir()
        self._download_counter += 1
        dl_id = self._download_counter
        row = DownloadRow(name, in_progress=True)
        row.cancel_button.clicked.connect(lambda: self._cancel_download(dl_id))
        self.downloads_layout.insertWidget(0, row)
        self.active_downloads[dl_id] = ActiveDownload(row, name, magnet)
        self._update_download_counts()
        self.tasks.submit_download(dl_id, magnet, folder)

    @staticmethod
    def _find_in_folder(folder: str, name: str) -> str | None:
        """Return an entry in `folder` whose name contains `name`, if any."""
        wanted = name.lower()
        for entry in os.listdir(folder):
            if not entry.startswith(".") and wanted in entry.lower():
                return entry
        return None

    def _cancel_download(self, dl_id: int) -> None:
        dl = self.active_downloads.get(dl_id)
        if not dl or dl.completed:
            return
        if dl.row.cancel_button:
            dl.row.cancel_button.setEnabled(False)
        dl.row.set_status("Cancelling...", "error")
        # Last: a download still waiting in the queue reports "Cancelled" right away
        self.tasks.cancel_download(dl_id)

    def _cancel_all_downloads(self) -> None:
        for dl_id in list(self.active_downloads):
            self._cancel_download(dl_id)

    def _update_download_counts(self) -> None:
        count = sum(not dl.completed for dl in self.active_downloads.values())
        self.downloads_page_count.setText(f"({count})")
        self.nav_buttons[DOWNLOADS_PAGE].setText(
            f"Downloads ({count})" if count else "Downloads"
        )

    # ── Streaming ─────────────────────────────────────────────────────────────

    def _watch(self, result: SearchResult) -> None:
        if not result.magnet:
            QMessageBox.warning(
                self, "Error", "No magnet link available for this torrent."
            )
            return
        if not self._release_player():
            return
        try:
            stream = StreamSession(
                self.torrent_service.session,
                result.magnet,
                str(STREAM_CACHE_DIR),
                prebuffer=buffer_bytes(self.settings["buffer_size"]),
                read_ahead_seconds=read_ahead_seconds(self.settings["read_ahead"]),
            )
        except RuntimeError as exc:  # e.g. it is already being downloaded
            QMessageBox.warning(self, "Can't stream", f"Couldn't start:\n{exc}")
            return
        self._open_player(stream, result.name, result.magnet)

    def _watch_local(self, path: str, key: str) -> None:
        """Play a finished download. `key` identifies it for resume: the magnet
        when known (shared with streaming), otherwise the path."""
        if not os.path.exists(path):
            QMessageBox.warning(self, "Can't play", f"Not found:\n{path}")
            return
        if not self._release_player():
            return
        self._open_player(LocalSource(path), os.path.basename(path), key)

    def _release_player(self) -> bool:
        """Ask before replacing what's playing. False if the user said no."""
        if self._player is None:
            return True
        reply = QMessageBox.question(
            self,
            "Watch something else?",
            "Stop the current video and watch this one instead?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        return self._stop_current_player()

    def _open_player(
        self, stream: StreamSession | LocalSource, title: str, key: str
    ) -> None:
        if self._stream_server is None:
            self._stream_server = StreamServer()
        self._player = PlayerView(
            stream,
            self._stream_server,
            title,
            resume=self.library.last_watched(key),
            on_progress=partial(self.library.save_progress, key, title),
            settings=self.settings,
            # Streams stay in the cache on Stop when a cache size is set
            keep_files=isinstance(stream, StreamSession)
            and cache_limit_bytes(self.settings["cache_size"]) > 0,
        )
        self._player.stopped.connect(self._close_player)
        self._player.fullscreen_changed.connect(self._on_player_fullscreen)
        self.player_layout.addWidget(self._player)
        self.nav_buttons[PLAYER_PAGE].show()
        self._navigate_to(PLAYER_PAGE)
        self._player.setFocus()  # so Space/F work right away

    def _on_player_fullscreen(self, on: bool) -> None:
        """Fullscreen video: hide the sidebar and margins, fill the screen."""
        if on:
            self._was_maximized = self.isMaximized()
            self.sidebar.hide()
            self.content_layout.setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
        else:
            self.sidebar.show()
            self.content_layout.setContentsMargins(*CONTENT_MARGINS)
            if self._was_maximized:
                self.showMaximized()
            else:
                self.showNormal()

    def _stop_current_player(self) -> bool:
        """Stop and remove the player, if any. False if the user said no."""
        if self._player is None:
            return True
        if not self._player.stop():
            return False
        self._close_player()
        return True

    def _close_player(self) -> None:
        if self._player is None:
            return
        entry = self._player.cache_entry()
        if entry is not None:
            mark_used(STREAM_CACHE_DIR, entry)  # most recently watched
        self.player_layout.removeWidget(self._player)
        self._player.deleteLater()
        self._player = None
        self._prune_stream_cache()
        self.nav_buttons[PLAYER_PAGE].hide()
        if self.stacked.currentIndex() == PLAYER_PAGE:
            self._navigate_to(SEARCH_PAGE)

    # ── Download folder: scan, delete, move ───────────────────────────────────

    def _download_dir(self) -> str:
        return self.path_entry.text().strip() or DEFAULT_DOWNLOAD_DIR

    def _save_download_dir(self) -> None:
        path = self.path_entry.text().strip()
        if path and path != self.settings["download_path"]:
            self._save_setting("download_path", path)

    def _on_download_dir_edited(self) -> None:
        self._save_download_dir()
        self._scan_download_folder()

    def _browse_download_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Download Folder")
        if folder:
            self.path_entry.setText(folder)
            self._on_download_dir_edited()

    def _scan_download_folder(self) -> None:
        """Sync the "existing file" rows with what is in the download folder."""
        folder = self._download_dir()
        try:
            entries = [e for e in os.listdir(folder) if not e.startswith(".")]
        except OSError:
            entries = []
        on_disk = {_normalize(entry): entry for entry in sorted(entries)}

        for key, row in list(self._existing_rows.items()):
            if key not in on_disk:  # deleted outside the app, or folder changed
                self._remove_row(row)

        # Don't show a second row for something we are downloading or deleting
        busy = {_normalize(dl.name) for dl in self.active_downloads.values()}
        busy |= {
            _normalize(os.path.basename(path))
            for path, _row in self._pending_deletes.values()
        }
        for key, name in on_disk.items():
            if key not in busy and key not in self._existing_rows:
                row = DownloadRow(name, in_progress=False)
                path = os.path.join(folder, name)
                if has_videos(path):
                    row.set_watchable(True)
                    row.watch_button.clicked.connect(
                        partial(self._watch_local, path, "file:" + _normalize(path))
                    )
                self._existing_rows[key] = row
                self.downloads_layout.insertWidget(
                    self.downloads_layout.count() - 1, row
                )
        self._update_download_counts()

    def _all_download_rows(self) -> list[DownloadRow]:
        return [*self._existing_rows.values()] + [
            dl.row for dl in self.active_downloads.values()
        ]

    def _remove_row(self, row: DownloadRow) -> None:
        for key, existing in list(self._existing_rows.items()):
            if existing is row:
                del self._existing_rows[key]
        for dl_id, dl in list(self.active_downloads.items()):
            if dl.row is row:
                del self.active_downloads[dl_id]
        self.downloads_layout.removeWidget(row)
        row.deleteLater()
        self._update_download_counts()

    def _remove_download(self, dl_id: int) -> None:
        dl = self.active_downloads.get(dl_id)
        if dl:
            self._remove_row(dl.row)

    def _delete_selected(self) -> None:
        existing = [row for row in self._existing_rows.values() if row.is_selected]
        active = [
            (dl_id, dl)
            for dl_id, dl in self.active_downloads.items()
            if dl.row.is_selected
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

        folder = self._download_dir()
        for row in existing:
            self._delete_path(os.path.join(folder, row.real_name), row)
        for dl_id, dl in active:
            if dl.completed:
                self._delete_path(dl.path or os.path.join(folder, dl.name), dl.row)
            else:
                self._cancel_download(dl_id)  # cancelling also deletes partial files

    def _delete_path(self, target: str, row: DownloadRow | None = None) -> None:
        """Delete exactly `target` from disk in the background."""
        if not os.path.exists(target):
            if row:
                self._remove_row(row)
            else:
                QMessageBox.warning(self, "Not Found", f"File not found:\n{target}")
            return
        self._delete_counter += 1
        task_id = f"delete:{self._delete_counter}"
        self._pending_deletes[task_id] = (target, row)
        self.tasks.submit_delete(task_id, target)

    def _move_selected(self) -> None:
        rows = [row for row in self._existing_rows.values() if row.is_selected]
        if not rows:
            return
        folder = self._download_dir()
        destination = QFileDialog.getExistingDirectory(
            self, "Select destination folder", folder
        )
        if not destination:
            return

        failed: list[str] = []
        for row in rows:
            src = os.path.join(folder, row.real_name)
            dst = os.path.join(destination, row.real_name)
            if not os.path.exists(src):
                failed.append(f"{row.real_name}: not found")
            elif os.path.exists(dst):
                failed.append(f"{row.real_name} already exists in destination")
            else:
                try:
                    shutil.move(src, dst)
                except OSError as exc:
                    failed.append(f"{row.real_name}: {exc}")
                else:
                    self._remove_row(row)
        if failed:
            QMessageBox.warning(self, "Move Errors", "\n".join(failed))

    # ── Background task callbacks ─────────────────────────────────────────────

    def _on_task_result(self, task_type: str, task_id: object, result: object) -> None:
        if task_type == "search":
            # Ignore results of an older search that finished after a newer one
            if task_id == self._latest_search_id:
                self._show_results(result)
        elif task_type == "delete":
            _path, row = self._pending_deletes.pop(task_id, (None, None))
            if row:
                self._remove_row(row)

    def _on_task_progress(self, task_type: str, task_id: object, payload: dict) -> None:
        dl = self.active_downloads.get(task_id) if task_type == "download" else None
        if not dl:
            return

        status = payload.get("status")
        if status == "queued":
            dl.row.set_status("Queued...", "warn")
        elif status == "fetching_metadata":
            dl.row.set_status("Fetching metadata...", "warn")
        elif status == "downloading":
            info = (
                f"{payload['speed']:.1f} MB/s | {payload['peers']} peers | "
                f"ETA {payload['eta']} | "
                f"{payload['downloaded']:.1f}/{payload['total']:.1f} MB"
            )
            dl.row.set_progress(payload["progress"], info)
        elif status == "complete":
            dl.completed = True
            # The torrent's own name/path can differ from the search title
            dl.name = payload.get("name") or dl.name
            dl.path = payload.get("path")
            dl.row.real_name = dl.name
            dl.row.mark_complete()
            if dl.path and has_videos(dl.path):
                dl.row.set_watchable(True)
                # Same key as streaming it, so resume works across both
                dl.row.watch_button.clicked.connect(
                    partial(self._watch_local, dl.path, dl.magnet)
                )
            self._update_download_counts()

    def _on_task_error(self, task_type: str, task_id: object, msg: str) -> None:
        if task_type == "search":
            if task_id == self._latest_search_id:
                self.results_count.setText(f"Error: {msg}")

        elif task_type == "download":
            dl = self.active_downloads.get(task_id)
            if not dl:
                return
            cancelled = "cancelled" in msg.lower()
            text = "Cancelled" if cancelled else f"Error: {truncate(msg, 40)}"
            dl.row.set_status(text, "error")
            QTimer.singleShot(
                3000 if cancelled else 10000,
                lambda: self._remove_download(task_id),
            )

        elif task_type == "delete":
            info = self._pending_deletes.pop(task_id, None)
            if not info:
                return
            target, row = info
            if row and not os.path.exists(target):  # already gone: just drop the row
                self._remove_row(row)
            else:
                QMessageBox.warning(
                    self,
                    "Error",
                    f"Failed to delete '{os.path.basename(target)}':\n{msg}",
                )

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._stop_current_player():  # the user chose to keep streaming
            event.ignore()
            return
        if self._stream_server:
            self._stream_server.shutdown()
        self.home_page.shutdown()
        self.tasks.shutdown()
        self.settings.update(
            theme="dark" if self._dark else "light",
            default_category=self.category_box.currentText(),
            default_subcategory=self.subcategory_box.currentText(),
            default_limit=self.limit_box.currentText(),
            default_sort=self.sort_box.currentText(),
            sort_ascending=self.sort_ascending,
            download_path=self.path_entry.text().strip(),
            max_concurrent_downloads=safe_int(self.concurrent_box.currentText()) or 2,
        )
        save_settings(self.settings)
        event.accept()
