"""The main application window: a search page and a downloads page."""

from __future__ import annotations

import dataclasses
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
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
from nyaatorrent.backend.grouping import (
    Card,
    ResultGroup,
    group_results,
    variant_labels,
)
from nyaatorrent.backend.library import Library, is_finished
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.release_checks import (
    best_order,
    parse_nyaa_size,
    safety_check,
    safety_reasons,
)
from nyaatorrent.backend.search import SEARCH_FILTERS
from nyaatorrent.backend.torrent_service import TorrentService
from nyaatorrent.gui.easter_egg import EasterEggController
from nyaatorrent.gui.home_page import HomePage
from nyaatorrent.gui.result_groups import GroupChips, GroupSection, HiddenGroupsRow
from nyaatorrent.gui.settings import (
    AUDIO_LANGUAGE_OPTIONS,
    BUFFER_SIZE_OPTIONS,
    CACHE_SIZE_OPTIONS,
    CONCURRENT_DOWNLOAD_OPTIONS,
    DEFAULT_DOWNLOAD_DIR,
    LIMIT_OPTIONS,
    READ_AHEAD_OPTIONS,
    SEARCH_HISTORY_LIMIT,
    SORT_BEST,
    SORT_OPTIONS,
    SUBTITLE_LANGUAGE_OPTIONS,
    UI_SCALE_OPTIONS,
    VIDEO_PLAYER_OPTIONS,
    buffer_bytes,
    cache_limit_bytes,
    hidden_groups,
    load_downloads,
    load_search_history,
    load_settings,
    read_ahead_seconds,
    save_downloads,
    save_search_history,
    save_settings,
)
from nyaatorrent.gui.smooth_scroll import SmoothScroller, install_smooth_scrolling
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
from nyaatorrent.gui.utils import (
    episode_label,
    format_time,
    safe_int,
    truncate,
)
from nyaatorrent.gui.widgets import DownloadRow, ResultCard
from nyaatorrent.streaming.cache import (
    cache_usage,
    mark_used,
    part_file_name,
    prune_cache,
)
from nyaatorrent.streaming.engine import StreamSession
from nyaatorrent.streaming.episodes import info_hash, torrent_url
from nyaatorrent.streaming.go_engine import EngineProcess, GoStreamSession, engine_exe
from nyaatorrent.streaming.local import LocalSource, has_videos
from nyaatorrent.streaming.player import STREAM_CACHE_DIR, PlayerView
from nyaatorrent.streaming.server import StreamServer
from nyaatorrent.streaming.vlc_backend import vlc_available
from nyaatorrent.streaming.warmup import GoWarmer, TorrentWarmer

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

CONTENT_MARGINS = (34, 28, 34, 24)

# DwmSetWindowAttribute (Windows 11+; older Windows rejects them, harmlessly)
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_BORDER_COLOR = 34
_DWMWCP_DEFAULT, _DWMWCP_DONOTROUND = 0, 1
_DWMWA_COLOR_DEFAULT, _DWMWA_COLOR_NONE = 0xFFFFFFFF, 0xFFFFFFFE


def set_window_frame_hidden(window: QWidget, hidden: bool) -> None:
    """Windows 11 draws a 1 px accent border and rounded corners around
    top-level windows, which shows as a thin line around fullscreen video.
    `hidden` turns both off; False puts the system default back."""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = int(window.winId())
        dwm = ctypes.windll.dwmapi
        for attribute, value in (
            (
                _DWMWA_BORDER_COLOR,
                _DWMWA_COLOR_NONE if hidden else _DWMWA_COLOR_DEFAULT,
            ),
            (
                _DWMWA_WINDOW_CORNER_PREFERENCE,
                _DWMWCP_DONOTROUND if hidden else _DWMWCP_DEFAULT,
            ),
        ):
            data = ctypes.c_uint(value)
            dwm.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attribute),
                ctypes.byref(data),
                ctypes.c_uint(ctypes.sizeof(data)),
            )
    except (AttributeError, OSError):
        pass  # no DWM (e.g. offscreen tests): nothing is drawn anyway


HOME_PAGE = 0
SEARCH_PAGE = 1
FAVORITES_PAGE = 2
DOWNLOADS_PAGE = 3
SETTINGS_PAGE = 4
PLAYER_PAGE = 5

SORT_SEEDERS = "Seeders"  # grouped: the package's own order inside a group
# Groups opened when results come in: from the top until about this many
# cards show (at least the top group)
OPEN_GROUPS_CARDS = 12
# A chip selection of this many groups or fewer opens them
OPEN_PICKED_GROUPS = 3

SORT_KEYS: dict[str, Callable[[SearchResult], float]] = {
    "Size": lambda r: parse_nyaa_size(r.size),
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
    folder: str = ""  # the download folder it was started in
    completed: bool = False
    paused: bool = False
    path: str | None = None  # where the files ended up, known once complete
    disk_name: str = ""  # the torrent's own name, known once it has metadata


class MainWindow(QMainWindow):
    # A Go stream's late close is done (emitted on the closing thread, so
    # queued to the GUI thread): what it left in the stream cache can go
    _late_close_done = Signal()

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
        # Grouped results (empty when the list is flat): the sections in the
        # list's order, the groups they show and the hidden groups' row
        self._sections: list[GroupSection] = []
        self._groups: list[ResultGroup] = []
        self._hidden_row: HiddenGroupsRow | None = None
        self._show_hidden = False  # "Hidden groups – show", for this search
        self._chip_selection: frozenset[str] = frozenset()  # empty: all groups
        # Groups the user folded or unfolded, by key, for the session
        self._group_open: dict[str, bool] = {}
        self._latest_search_id: str | None = None
        self._search_counter = 0
        # Set when the Search page opens showing an earlier search: the first
        # click into the box clears it for a new one (typing on the page doesn't)
        self._clear_on_edit = False

        # Download state
        self.active_downloads: dict[int, ActiveDownload] = {}
        self._download_counter = 0
        # Flagged releases (release_checks) the user chose to open: asked once
        self._risky_ok: set[str] = set()
        # Rows for files already in the download folder, keyed by _normalize(name)
        self._existing_rows: dict[str, DownloadRow] = {}
        # Background deletes in progress: task id -> (path, row)
        self._pending_deletes: dict[str, tuple[str, DownloadRow | None]] = {}
        self._delete_counter = 0

        # Streaming ("Watch"): the local server starts on first use
        self._stream_server: StreamServer | None = None
        self._player: PlayerView | None = None
        self._was_maximized = False  # window state to restore after fullscreen
        self._closed = False  # closeEvent done: everything is shut down

        concurrent = int(self.settings["max_concurrent_downloads"])
        self.torrent_service = TorrentService(active_downloads=concurrent)
        self.tasks = TaskManager(self.torrent_service)
        self.tasks.set_max_concurrent_downloads(concurrent)
        # Streams ("Watch") run on the Go torrent engine, a sidecar process
        # started on first use; libtorrent streams when it isn't there.
        # Downloads stay on libtorrent either way.
        self.engine: EngineProcess | None = (
            EngineProcess(STREAM_CACHE_DIR) if engine_exe() is not None else None
        )
        if self.engine is not None:
            self._late_close_done.connect(self._on_late_close_done)
            self.engine.on_late_close_done = self._emit_late_close_done
        # Gets a torrent ready while you look at it, so Watch starts at once
        prebuffer = lambda: buffer_bytes(self.settings["buffer_size"])  # noqa: E731
        enabled = lambda: bool(self.settings.get("prewarm_torrents", True))  # noqa: E731
        self.warmer: GoWarmer | TorrentWarmer = (
            GoWarmer(self.engine, STREAM_CACHE_DIR, prebuffer, enabled)
            if self.engine is not None
            else TorrentWarmer(
                self.torrent_service.session, STREAM_CACHE_DIR, prebuffer, enabled
            )
        )
        self._warm_timer = QTimer(self)
        self._warm_timer.setInterval(2000)
        self._warm_timer.timeout.connect(self.warmer.maintain)
        self._warm_timer.start()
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
        self._scroller: SmoothScroller | None = None
        self._apply_lite_mode()
        self._navigate_to(SEARCH_PAGE if self._lite() else HOME_PAGE)
        self._restore_downloads()  # before the scan, so they aren't listed twice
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

        self.filter_box = self._combo(
            list(SEARCH_FILTERS),
            self.settings["search_filter"],
            partial(self._save_setting, "search_filter"),
        )
        self.filter_box.setToolTip(
            "Trusted only: uploads by Nyaa's trusted users (green on the site).\n"
            "No remakes: hide re-uploads of other groups' releases (red)."
        )
        bar.addWidget(self.filter_box)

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

        self.group_btn = QPushButton("Group")
        self.group_btn.setObjectName("groupToggle")
        self.group_btn.setCheckable(True)
        self.group_btn.setChecked(bool(self.settings.get("group_results", True)))
        self.group_btn.setFixedHeight(40)
        self.group_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.group_btn.setToolTip(
            "Group the results by release group, the same release in other "
            "qualities on one card.\nThe sort then orders the releases inside "
            "each group."
        )
        self.group_btn.toggled.connect(self._on_group_toggle)
        bar.addWidget(self.group_btn)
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

        self.group_chips = GroupChips()
        self.group_chips.selection_changed.connect(self._on_chip_selection)
        self.group_chips.hide_requested.connect(self._hide_group)
        self.group_chips.hide()
        layout.addWidget(self.group_chips)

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
        app_title = QLabel("App")
        app_title.setObjectName("sectionTitle")
        form.addRow(app_title)
        self.lite_check = QCheckBox("Make the app lighter")
        self.lite_check.setChecked(bool(self.settings["lite_mode"]))
        self.lite_check.toggled.connect(self._on_lite_mode_toggle)
        form.addRow("Lite mode", self.lite_check)
        self.ui_scale_box = self._combo(
            UI_SCALE_OPTIONS,
            self.settings["ui_scale"],
            partial(self._save_setting, "ui_scale"),
            width=220,
        )
        form.addRow("Interface size", self.ui_scale_box)
        lite_hint = QLabel(
            "Lite mode skips everything from AniList (covers, show details, the "
            "Home page) and smooth scrolling: less network use, memory and CPU. "
            "Search, watching and downloads work the same.\n"
            "Interface size: makes everything bigger or smaller; restart the "
            "app to apply it."
        )
        lite_hint.setWordWrap(True)
        lite_hint.setObjectName("hint")
        form.addRow(lite_hint)

        section = QLabel("Player")
        section.setObjectName("sectionTitle")
        form.addRow(section)
        self.video_player_box = self._combo(
            VIDEO_PLAYER_OPTIONS,
            self.settings["video_player"],
            partial(self._save_setting, "video_player"),
            width=220,
        )
        form.addRow("Video player", self.video_player_box)
        player_hint = QLabel(
            "VLC plays nearly every release (10-bit video, any audio, styled "
            "subtitles). Qt is lighter but can't play some files. "
            "Applies the next time you press Watch."
            if vlc_available()
            else "VLC wasn't found, so Qt's player is used. Install VLC (64-bit) "
            "to play nearly every release."
        )
        player_hint.setWordWrap(True)
        player_hint.setObjectName("hint")
        form.addRow(player_hint)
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
        self.auto_next_check = QCheckBox("Start the next episode when one ends")
        self.auto_next_check.setChecked(bool(self.settings["auto_play_next"]))
        self.auto_next_check.toggled.connect(
            partial(self._save_setting, "auto_play_next")
        )
        form.addRow("Auto-play next episode", self.auto_next_check)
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
        self.prewarm_check = QCheckBox("Start videos faster")
        self.prewarm_check.setChecked(bool(self.settings["prewarm_torrents"]))
        self.prewarm_check.toggled.connect(
            partial(self._save_setting, "prewarm_torrents")
        )
        form.addRow("Fast start", self.prewarm_check)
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
            "Fast start: Watch gets the episode list from Nyaa instead of waiting "
            "for peers, and opening a result's details or episodes connects to its "
            "peers and fetches the first few MB, so Watch starts almost at once. "
            "Your IP is visible to that torrent's peers, as when watching. Off: "
            "nothing happens until you press Watch.\n"
            "Changes apply the next time you press Watch."
        )
        buffer_hint.setWordWrap(True)
        buffer_hint.setObjectName("hint")
        form.addRow(buffer_hint)

        search_title = QLabel("Search")
        search_title.setObjectName("sectionTitle")
        form.addRow(search_title)
        hidden_box = QWidget()
        self.hidden_groups_layout = QVBoxLayout(hidden_box)
        self.hidden_groups_layout.setContentsMargins(0, 0, 0, 0)
        self.hidden_groups_layout.setSpacing(6)
        form.addRow("Hidden release groups", hidden_box)
        self._refresh_hidden_groups_list()
        # Scrolls when the window is too short, instead of squashing the rows
        scroll, rows = self._scroll_list(0)
        rows.insertWidget(0, card)
        layout.addWidget(scroll, 1)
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

    def _navigate_to(self, index: int, auto_search: bool = True) -> None:
        previous = self.stacked.currentIndex()
        opening_search = index == SEARCH_PAGE and previous not in (
            SEARCH_PAGE,
            PLAYER_PAGE,
        )
        if opening_search:
            # Switching pages can move keyboard focus into the search box: that
            # must not clear it (a Home page poster just put its title there)
            self._clear_on_edit = False
        if index == HOME_PAGE and self._lite():
            index = SEARCH_PAGE  # no Home page (AniList) in Lite mode
        if index == HOME_PAGE:
            self.home_page.load_once()
        if index == SETTINGS_PAGE:
            self._update_cache_usage()
            self._refresh_hidden_groups_list()
        if index == FAVORITES_PAGE:
            self._refresh_favorites()  # picks up new favorites and progress
        self.stacked.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setProperty("active", i == index)
        self._refresh_nav_styles()
        if opening_search:  # after the switch: only the user's focus clears
            self._on_search_page_opened(auto_search)

    def _lite(self) -> bool:
        return bool(self.settings.get("lite_mode", False))

    def _on_lite_mode_toggle(self, on: bool) -> None:
        self._save_setting("lite_mode", on)
        self._apply_lite_mode()
        # Redraw cards with (or without) AniList covers and details
        self._render_results()
        self._refresh_favorites()

    def _apply_lite_mode(self) -> None:
        """Lite mode: no Home page (AniList lists and posters) and no smooth
        scrolling (it watches every input event)."""
        lite = self._lite()
        self.nav_buttons[HOME_PAGE].setVisible(not lite)
        app = QApplication.instance()
        if lite and self._scroller is not None:
            app.removeEventFilter(self._scroller)
            self._scroller = None
        elif not lite and self._scroller is None:
            self._scroller = install_smooth_scrolling(app)
        if lite and self.stacked.currentIndex() == HOME_PAGE:
            self._navigate_to(SEARCH_PAGE)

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
        for section in self._sections:
            section.apply_theme(self._dark)
        self._refresh_nav_styles()

    # ── Settings ──────────────────────────────────────────────────────────────

    def _save_setting(self, key: str, value: object) -> None:
        self.settings[key] = value
        save_settings(self.settings)

    # ── Stream cache ──────────────────────────────────────────────────────────

    def _active_cache_entries(self) -> set[str]:
        # Warm torrents write into the cache folder too: leave them alone
        keep = self.warmer.cache_entries()
        if self.engine is not None:
            # Go streams closed while their open was on its way: the engine
            # still has their data open until that close is done
            keep |= self.engine.closing_cache_entries()
        if self._player is not None:
            if entry := self._player.cache_entry():
                keep.add(entry)  # (a Go stream's "<info hash>.go" folder too)
            handle = getattr(self._player.stream, "handle", None)  # libtorrent only
            if handle is not None and not self._player.stream.closed:
                try:  # its pieces shared with other files
                    keep.add(part_file_name(handle))
                except RuntimeError:
                    pass  # the torrent went away meanwhile
        return keep

    def _prune_stream_cache(self) -> None:
        """Keep the stream cache within the chosen size (never touching what's
        playing)."""
        limit = cache_limit_bytes(self.settings["cache_size"])
        prune_cache(STREAM_CACHE_DIR, limit, keep=self._active_cache_entries())
        self._update_cache_usage()

    def _emit_late_close_done(self) -> None:
        """EngineProcess.on_late_close_done (called on the closing thread)."""
        try:
            self._late_close_done.emit()
        except RuntimeError:
            pass  # the window is already deleted (the app is closing)

    def _on_late_close_done(self) -> None:
        """A Go stream closed while its open was on its way is closed on the
        engine now: its data was kept by the last prune, trim it now."""
        if not self._closed:
            self._prune_stream_cache()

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
        names = categories.subcategory_names(self._selected_category_id())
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
        self._reorder_results()

    def _toggle_sort_direction(self) -> None:
        self.sort_ascending = not self.sort_ascending
        self.sort_dir_btn.setText("▲" if self.sort_ascending else "▼")
        self._save_setting("sort_ascending", self.sort_ascending)
        self._reorder_results()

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
        self._navigate_to(SEARCH_PAGE, auto_search=False)
        self._search()

    def _on_search_page_opened(self, auto_search: bool) -> None:
        nothing_yet = self._latest_search_id is None and not self.keyword_entry.text()
        if auto_search and nothing_yet and self.search_history:
            # First visit since the app started: show the last search again
            self.keyword_entry.setText(self.search_history[0])
            self._search()
        self._clear_on_edit = bool(self.keyword_entry.text().strip())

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
        self._show_hidden = False
        self._chip_selection = frozenset()
        self.results_count.setText("Searching...")
        self._search_counter += 1
        self._latest_search_id = f"search:{self._search_counter}"
        self.tasks.submit_search(
            self._latest_search_id,
            category,
            subcategory,
            keyword,
            limit,
            SEARCH_FILTERS.get(self.filter_box.currentText(), 0),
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
        if self._grouped():
            self._render_groups()
            return
        results = self._sorted_results(self._last_results)
        self.results_count.setText(f"{len(results)} results")
        for result in results:
            card = self._make_card(result)
            self._result_cards.append(card)
            self.results_layout.insertWidget(self.results_layout.count() - 1, card)

    def _reorder_results(self) -> None:
        """Put the shown cards in the current sort order. The cards are moved,
        not rebuilt: their covers, open details and episode lists stay."""
        if self._sections:
            self._reorder_groups()
            return
        cards = {id(card.result): card for card in self._result_cards}
        results = self._last_results
        if len(cards) != len(self._result_cards) or set(cards) != {
            id(r) for r in results
        }:
            self._render_results()  # the cards don't match the results
            return
        order = [cards[id(r)] for r in self._sorted_results(results)]
        for card in order:
            self.results_layout.removeWidget(card)
        for card in order:
            self.results_layout.insertWidget(self.results_layout.count() - 1, card)
        self._result_cards = order

    def _sorted_results(self, results: list[SearchResult]) -> list[SearchResult]:
        choice = self.sort_box.currentText()
        if choice == SORT_BEST:  # best first; ▲ turns it around
            ranked = best_order(results)
            return ranked[::-1] if self.sort_ascending else ranked
        key = SORT_KEYS.get(choice)
        if key is None:  # "Default": keep Nyaa's order
            return list(results)
        return sorted(results, key=key, reverse=not self.sort_ascending)

    def _clear_results(self) -> None:
        for section in self._sections:  # (their cards go with them)
            self.results_layout.removeWidget(section)
            section.hide()
            section.deleteLater()
        self._sections = []
        self._groups = []
        if self._hidden_row is not None:
            self.results_layout.removeWidget(self._hidden_row)
            self._hidden_row.deleteLater()
            self._hidden_row = None
        for card in self._result_cards:
            self.results_layout.removeWidget(card)
            card.deleteLater()
        self._result_cards.clear()
        self.group_chips.hide()

    # ── Grouped results ───────────────────────────────────────────────────────

    def _grouped(self) -> bool:
        return bool(self.settings.get("group_results", True))

    def _on_group_toggle(self, on: bool) -> None:
        self._save_setting("group_results", on)
        self._render_results()

    def _result_groups(self) -> list[ResultGroup]:
        """The last results by release group; inside a group, the sort box's
        order (Seeders: the package's own order)."""
        hidden = hidden_groups(self.settings)
        results = self._last_results
        if self.sort_box.currentText() == SORT_SEEDERS:
            return group_results(results, reverse=self.sort_ascending, hidden=hidden)
        return group_results(
            results, order=self._sorted_results(results), hidden=hidden
        )

    def _render_groups(self) -> None:
        self._groups = self._result_groups()
        shown = 0  # cards shown by the groups opened so far
        for group in self._groups:
            if group.hidden and not self._show_hidden:
                is_open = False  # hidden groups wait folded (no cards made)
            else:
                is_open = self._group_open.get(group.key)
                if is_open is None:
                    is_open = not group.hidden and shown < OPEN_GROUPS_CARDS
            if is_open and not group.hidden:
                shown += len(group.cards)
            section = GroupSection(group, self._make_group_card, is_open, self._dark)
            section.open_changed.connect(self._on_group_open_changed)
            section.only_requested.connect(self._only_group)
            section.hide_requested.connect(self._hide_group)
            self._sections.append(section)
            self.results_layout.insertWidget(self.results_layout.count() - 1, section)
        self._hidden_row = HiddenGroupsRow()
        self._hidden_row.clicked.connect(self._show_hidden_groups)
        self.results_layout.insertWidget(
            self.results_layout.count() - 1, self._hidden_row
        )
        self._update_group_visibility()

    def _make_group_card(self, card: Card) -> ResultCard:
        """A release's card (GroupSection makes them when it first opens),
        showing the variant the user watched or favorited, else the package's
        best (most seeded)."""
        members = list(card.members)
        chosen = next(
            (r for r in members if self.library.last_watched(r.magnet)),
            next((r for r in members if self.library.is_favorite(r.magnet)), None),
        )
        widget = self._make_card(
            chosen or card.best,
            variants=list(zip(variant_labels(card), members, strict=True)),
        )
        self._result_cards.append(widget)
        return widget

    def _on_variant(self, card: ResultCard, result: SearchResult) -> None:
        """A card's quality picker chose another variant of its release."""
        card.set_result(
            result,
            is_favorite=self.library.is_favorite(result.magnet),
            info=self._watch_info(result.magnet),
            progress=self.library.last_watched(result.magnet),
        )

    def _update_group_visibility(self) -> None:
        """The hidden groups' row, the chips and which sections show."""
        listed = [g for g in self._groups if self._show_hidden or not g.hidden]
        hidden = [g.name for g in self._groups if g.hidden]
        if self._hidden_row is not None:
            self._hidden_row.set_count(hidden)
            self._hidden_row.setVisible(bool(hidden) and not self._show_hidden)
        total = sum(g.files for g in listed)
        releases = sum(len(g.cards) for g in listed)
        self.results_count.setText(  # what is shown, like the All chip
            f"{total} results · {releases} releases · {len(listed)} groups"
        )
        self.group_chips.set_groups(listed, total, self._chip_selection)
        self.group_chips.setVisible(bool(listed))
        self._chip_selection = self.group_chips.selected
        self._filter_sections()

    def _filter_sections(self) -> None:
        """Only the groups the chips picked (all when none), never hidden
        ones (unless shown for this search). Sections are shown or hidden,
        never rebuilt."""
        picked = self._chip_selection
        for section in self._sections:
            group = section.group
            allowed = self._show_hidden or not group.hidden
            section.setVisible(allowed and (not picked or group.key in picked))

    def _on_chip_selection(self, picked: frozenset[str]) -> None:
        self._chip_selection = picked
        if picked and len(picked) <= OPEN_PICKED_GROUPS:
            for section in self._sections:  # a few groups picked: open them
                if section.key in picked and not section.is_open:
                    section.set_open(True)
        self._filter_sections()

    def _only_group(self, key: str) -> None:
        """A header's "Only this group": the chips pick just that group."""
        self.group_chips.set_selected(frozenset({key}))
        self._on_chip_selection(self.group_chips.selected)

    def _on_group_open_changed(self, key: str, is_open: bool) -> None:
        self._group_open[key] = is_open

    def _show_hidden_groups(self) -> None:
        self._show_hidden = True
        self._update_group_visibility()

    def _hide_group(self, key: str, name: str) -> None:
        """ "Hide this group": gone from the results (a row at the end stands
        for it) until unhidden in Settings."""
        if not key:
            return  # the Unknown bucket isn't a group
        hidden = hidden_groups(self.settings)
        hidden[key] = name
        self._save_setting("hidden_groups", hidden)
        self._set_group_hidden(key, True)
        self._refresh_hidden_groups_list()

    def _unhide_group(self, key: str) -> None:
        hidden = hidden_groups(self.settings)
        hidden.pop(key, None)
        self._save_setting("hidden_groups", hidden)
        self._set_group_hidden(key, False)
        self._refresh_hidden_groups_list()

    def _set_group_hidden(self, key: str, on: bool) -> None:
        """Mark a shown group (un)hidden in place: no cards are rebuilt."""
        if not self._sections:
            return
        self._groups = [
            dataclasses.replace(g, hidden=on) if g.key == key else g
            for g in self._groups
        ]
        for section in self._sections:
            if section.key == key:
                section.group = dataclasses.replace(section.group, hidden=on)
        if on:
            self._chip_selection = self._chip_selection - {key}
        self._update_group_visibility()

    def _reorder_groups(self) -> None:
        """The sort changed: the cards inside each group move (the groups keep
        the package's order); nothing is rebuilt."""
        groups = self._result_groups()
        if [g.key for g in groups] != [s.key for s in self._sections]:
            self._render_results()  # not the same results
            return
        hidden = {g.key for g in self._groups if g.hidden}
        self._groups = [dataclasses.replace(g, hidden=g.key in hidden) for g in groups]
        for section, group in zip(self._sections, self._groups, strict=True):
            section.set_group(group)
        self._result_cards = [c for s in self._sections for c in s.cards]

    def _refresh_hidden_groups_list(self) -> None:
        """Settings: the hidden release groups, each with an Unhide button."""
        layout = self.hidden_groups_layout
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        hidden = hidden_groups(self.settings)
        if not hidden:
            none = QLabel("None. Right-click a group in the search results to hide it.")
            none.setObjectName("hint")
            none.setWordWrap(True)
            layout.addWidget(none)
            return
        for key, name in sorted(hidden.items(), key=lambda kv: kv[1].lower()):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(12)
            label = QLabel(name)
            label.setTextFormat(Qt.TextFormat.PlainText)
            line.addWidget(label)
            unhide = QPushButton("Unhide")
            unhide.setFixedHeight(30)
            unhide.setCursor(Qt.CursorShape.PointingHandCursor)
            unhide.clicked.connect(partial(self._unhide_group, key))
            line.addWidget(unhide)
            line.addStretch()
            layout.addWidget(row)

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
        if watched is self.keyword_entry:
            if event.type() == QEvent.Type.FocusIn and event.reason() not in (
                Qt.FocusReason.ActiveWindowFocusReason,  # just back in the app
                Qt.FocusReason.PopupFocusReason,  # the history list closed
            ):
                if self._clear_on_edit:  # back on the page: start a new search
                    self._clear_on_edit = False
                    self.keyword_entry.clear()
            if event.type() == QEvent.Type.MouseButtonPress and self.search_history:
                QTimer.singleShot(0, self._show_history_popup)
        return super().eventFilter(watched, event)

    def _show_history_popup(self) -> None:
        self._history_completer.setCompletionPrefix("")
        self._history_completer.complete()

    # ── Favorites and watch progress ──────────────────────────────────────────

    def _make_card(
        self,
        result: SearchResult,
        variants: list[tuple[str, SearchResult]] | None = None,
    ) -> ResultCard:
        card = ResultCard(
            result,
            self._dark,
            self._download,
            self._watch,
            self._toggle_favorite,
            is_favorite=self.library.is_favorite(result.magnet),
            info=self._watch_info(result.magnet),
            details=not self._lite(),  # Lite mode: no AniList covers or details
            progress=self.library.last_watched(result.magnet),
            cache_dir=STREAM_CACHE_DIR,
            variants=variants or (),
            on_variant=self._on_variant,
        )
        card.expanded.connect(self._on_card_expanded)
        card.interested.connect(self._prewarm)
        return card

    def _prewarm(self, result: SearchResult) -> None:
        if not result.magnet:
            return
        progress = self.library.last_watched(result.magnet)
        hint, fraction = None, 0.0
        if progress and not is_finished(progress):
            hint = progress["episode"]
            duration = progress.get("duration") or 0
            if duration > 0:  # warm the part it resumes at
                fraction = (progress.get("position") or 0) / duration
        self.warmer.warm(result.magnet, torrent_url(result), hint, fraction)

    def _on_card_expanded(self, card: ResultCard) -> None:
        """One open card at a time: fold the others in the same list."""
        for other in self._result_cards + self._favorite_cards:
            if other is not card and other.is_expanded:
                other.collapse_details()

    def _watch_info(self, magnet: str) -> str:
        progress = self.library.last_watched(magnet)
        if not progress:
            return ""
        name = episode_label(progress["episode_name"])
        if is_finished(progress):
            return f"Watched: {name}"
        position = format_time(progress["position"])
        return f"Last watched: {name} at {position}"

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

    def _confirm_risky(self, magnet: str, name: str, size: str, action: str) -> bool:
        """Ask before `action` ("Watch", "Download") on a release whose name or
        size looks wrong (release_checks); once per release a session."""
        reasons = safety_reasons(safety_check(name, size))
        if not reasons or magnet in self._risky_ok:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("This release looks wrong")
        box.setTextFormat(Qt.TextFormat.PlainText)  # names are not HTML
        box.setText(f"{name}\n\n" + "\n\n".join(reasons))
        go = box.addButton(f"{action} anyway", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not go:
            return False
        self._risky_ok.add(magnet)
        return True

    def _download(self, magnet: str, name: str, size: str = "") -> None:
        if not magnet:
            QMessageBox.warning(
                self, "Error", "No magnet link available for this torrent."
            )
            return
        if any(dl.magnet == magnet for dl in self.active_downloads.values()):
            return
        if not self._confirm_risky(magnet, name, size, "Download"):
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
        self.warmer.discard(magnet)  # it may be warm (added for streaming)
        self._start_download(magnet, name, folder)

    def _start_download(
        self,
        magnet: str,
        name: str,
        folder: str,
        paused: bool = False,
        disk_name: str = "",
    ) -> None:
        self._download_counter += 1
        dl_id = self._download_counter
        row = DownloadRow(name, in_progress=True)
        row.cancel_button.clicked.connect(lambda: self._cancel_download(dl_id))
        row.pause_button.clicked.connect(lambda: self._toggle_download_pause(dl_id))
        row.set_paused(paused)
        self.downloads_layout.insertWidget(0, row)
        self.active_downloads[dl_id] = ActiveDownload(
            row, name, magnet, folder=folder, paused=paused, disk_name=disk_name
        )
        self._update_download_counts()
        self.tasks.submit_download(dl_id, magnet, folder, paused=paused)
        self._save_downloads()

    def _restore_downloads(self) -> None:
        """Continue the downloads that were unfinished when the app closed.
        libtorrent checks what's already on disk, so they pick up where they
        left off."""
        # Oldest first, as they were started: same queue order, and (each new
        # row goes on top) the same order on screen
        for item in load_downloads():
            if not any(
                dl.magnet == item["magnet"] for dl in self.active_downloads.values()
            ):
                self._start_download(
                    item["magnet"],
                    item["name"],
                    item["folder"],
                    item["paused"],
                    # Known from last time: the folder scan mustn't list its
                    # partial files as a finished item (a paused download
                    # never gets its metadata to tell us again)
                    item["disk_name"],
                )

    def _save_downloads(self) -> None:
        save_downloads(
            [
                {
                    "magnet": dl.magnet,
                    "name": dl.name,
                    "folder": dl.folder,
                    "paused": dl.paused,
                    "disk_name": dl.disk_name,
                }
                for _dl_id, dl in sorted(self.active_downloads.items())
                if not dl.completed and dl.folder
            ]
        )

    def _toggle_download_pause(self, dl_id: int) -> None:
        dl = self.active_downloads.get(dl_id)
        if not dl or dl.completed:
            return
        dl.paused = not dl.paused
        dl.row.set_paused(dl.paused)
        if not dl.paused:
            dl.row.set_status("Resuming...", "warn")
        self.tasks.set_download_paused(dl_id, dl.paused)
        self._save_downloads()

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
        if dl.row.pause_button:
            dl.row.pause_button.setEnabled(False)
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

    def _watch(self, result: SearchResult, episode: str | None = None) -> None:
        """Stream a result; `episode` is the path of the one to start with."""
        if not result.magnet:
            QMessageBox.warning(
                self, "Error", "No magnet link available for this torrent."
            )
            return
        if self._player is not None and self._player.plays_torrent(
            info_hash(result.magnet)
        ):
            # Already streaming it: switch episodes instead of starting over
            self._player.play_episode(episode)
            self._navigate_to(PLAYER_PAGE)
            return
        if not self._confirm_risky(result.magnet, result.name, result.size, "Watch"):
            return
        if not self._release_player():
            return
        fast = bool(self.settings.get("prewarm_torrents", True))
        borrowed = self.torrent_service.borrow(result.magnet)
        if borrowed is None and self.engine is not None:
            # The Go engine: opens in the background, so this never blocks
            try:
                stream = GoStreamSession(
                    self.engine,
                    result.magnet,
                    STREAM_CACHE_DIR,
                    prebuffer=buffer_bytes(self.settings["buffer_size"]),
                    read_ahead_seconds=read_ahead_seconds(self.settings["read_ahead"]),
                    torrent_url=torrent_url(result) if fast else None,
                    warm=self.warmer.take(result.magnet),
                )
            except RuntimeError as exc:
                QMessageBox.warning(self, "Can't stream", f"Couldn't start:\n{exc}")
                return
            self._open_player(stream, result.name, result.magnet, episode)
            return
        if borrowed is not None:
            # Downloading it: watch the download as it comes in
            torrent_id, handle, folder = borrowed
            on_close = partial(self.torrent_service.give_back, torrent_id)
        else:
            folder, handle = str(STREAM_CACHE_DIR), self.warmer.take(result.magnet)
            on_close = None
        # Can take a moment: the same torrent stopped just before must be gone
        # from the session first (engine.wait_until_removed)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            stream = StreamSession(
                self.torrent_service.session,
                result.magnet,
                folder,
                prebuffer=buffer_bytes(self.settings["buffer_size"]),
                read_ahead_seconds=read_ahead_seconds(self.settings["read_ahead"]),
                torrent_url=torrent_url(result) if fast else None,
                handle=handle,
                on_close=on_close,
            )
        except RuntimeError as exc:
            error: RuntimeError | None = exc
        else:
            error = None
        finally:
            QApplication.restoreOverrideCursor()
        if error is not None:
            if on_close is not None:
                on_close()
            QMessageBox.warning(self, "Can't stream", f"Couldn't start:\n{error}")
            return
        self._open_player(stream, result.name, result.magnet, episode)

    def _watch_local(self, path: str, key: str) -> None:
        """Play a finished download. `key` identifies it for resume: the magnet
        when known (shared with streaming), otherwise the path."""
        if not os.path.exists(path):
            self._warn_plain("Can't play", f"Not found:\n{path}")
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
        self,
        stream: StreamSession | GoStreamSession | LocalSource,
        title: str,
        key: str,
        start_episode: str | None = None,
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
            keep_files=isinstance(stream, (StreamSession, GoStreamSession))
            and cache_limit_bytes(self.settings["cache_size"]) > 0,
            start_episode=start_episode,
        )
        self._player.stopped.connect(self._close_player)
        self._player.fullscreen_changed.connect(self._on_player_fullscreen)
        self.player_layout.addWidget(self._player)
        self.nav_buttons[PLAYER_PAGE].show()
        self._navigate_to(PLAYER_PAGE)
        self._player.setFocus()  # so Space/F work right away

    def _on_player_fullscreen(self, on: bool) -> None:
        """Fullscreen video: hide the sidebar and margins, fill the screen.

        Edge to edge and black: no sky behind the video (pixels the native
        video window leaves at fractional scales showed as light lines) and
        no Windows 11 window border."""
        if on:
            self._was_maximized = self.isMaximized()
            self.sidebar.hide()
            self.content_layout.setContentsMargins(0, 0, 0, 0)
            self.sky.set_blackout(True)
            self.showFullScreen()
            set_window_frame_hidden(self, True)
        else:
            set_window_frame_hidden(self, False)
            self.sky.set_blackout(False)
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
        player, self._player = self._player, None
        self.player_layout.removeWidget(player)
        player.hide()  # its overlays and shortcuts too, before it's deleted
        player.deleteLater()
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
            _normalize(dl.disk_name)
            for dl in self.active_downloads.values()
            if dl.disk_name and not dl.completed
        }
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

    def _note_disk_name(self, dl: ActiveDownload, name: str) -> None:
        """The torrent's own name is known: drop a row the folder scan made for
        its partial files (it is still downloading)."""
        if dl.disk_name == name:
            return
        dl.disk_name = name
        self._save_downloads()  # remembered for the next start (see restore)
        row = self._existing_rows.get(_normalize(name))
        if row is not None:
            self._remove_row(row)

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
            if dl.completed and dl.path:
                self._delete_path(dl.path, dl.row)
            elif dl.completed:
                # Failed download: its files are under the torrent's name in
                # the folder it was started in. The name can come from the
                # (anyone's) Nyaa title: only ever a plain name in that folder,
                # never "..", "C:" or "a/../.." pointing somewhere else.
                name = dl.disk_name or dl.name
                if name == os.path.basename(name) and name.strip(". "):
                    self._delete_path(os.path.join(dl.folder or folder, name), dl.row)
                else:
                    self._remove_row(dl.row)
            else:
                self._cancel_download(dl_id)  # cancelling also deletes partial files

    def _delete_path(self, target: str, row: DownloadRow | None = None) -> None:
        """Delete exactly `target` from disk in the background."""
        real = os.path.realpath(target)
        protected = {
            os.path.normcase(os.path.realpath(self._download_dir())),
            os.path.normcase(os.path.realpath(os.path.expanduser("~"))),
        }
        # Nor anything that contains them (a parent folder, a drive root)
        inside = os.path.normcase(real).rstrip("\\/") + os.sep
        if (
            os.path.normcase(real) in protected
            or any(path.startswith(inside) for path in protected)
            or os.path.dirname(real) == real
        ):
            self._warn_plain("Not deleted", f"Refusing to delete this folder:\n{real}")
            return
        if not os.path.exists(target):
            if row:
                self._remove_row(row)
            else:
                self._warn_plain("Not Found", f"File not found:\n{target}")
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
        # Only with metadata: before it, the name is just the magnet's dn (the
        # title), which would replace the real name remembered from last time
        if payload.get("name") and status == "downloading":
            self._note_disk_name(dl, payload["name"])
        if status == "paused":
            # A late report from before the user pressed Resume must not flip
            # the button back to "Resume" (pressing it would then pause again)
            if dl.paused:
                dl.row.set_paused(True)
            if "progress" in payload:
                dl.row.set_progress(payload["progress"])
        elif status == "queued":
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
            self._save_downloads()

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
            dl.completed = True  # finished, if not well: not continued next time
            self._save_downloads()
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
                self._warn_plain(
                    "Error", f"Failed to delete '{os.path.basename(target)}':\n{msg}"
                )

    def _warn_plain(self, title: str, text: str) -> None:
        """A warning whose text (with torrent/file names) is never read as HTML."""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closed:
            event.accept()
            return
        if not self._stop_current_player():  # the user chose to keep streaming
            event.ignore()
            return
        self._closed = True
        self._warm_timer.stop()  # no more maintain() on a closed warmer
        if self.engine is not None:
            self.engine.on_late_close_done = None
        if self._stream_server:
            self._stream_server.shutdown()
        self.warmer.close()
        if self.engine is not None:
            self.engine.shutdown()  # (after the warmer closed its handles)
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
