"""The player view: play a torrent's video while it downloads.

Shown as a page inside the main window; the video can go fullscreen.
Keyboard shortcuts follow VLC (see PlayerView._create_shortcuts).
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from PySide6.QtCore import QLocale, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QShortcut,
    QShowEvent,
)
from PySide6.QtMultimedia import (
    QAudioOutput,
    QMediaMetaData,
    QMediaPlayer,
    QVideoFrame,
    QVideoSink,
)
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from nyaatorrent.backend.library import is_finished
from nyaatorrent.gui.settings import (
    AUDIO_FILE_DEFAULT,
    SUBTITLES_FIRST,
    SUBTITLES_OFF,
)
from nyaatorrent.gui.styles import set_role
from nyaatorrent.gui.utils import episode_label, format_time
from nyaatorrent.gui.widgets import ElidingLabel
from nyaatorrent.streaming.engine import StreamClosedError, StreamSession, VideoFile
from nyaatorrent.streaming.external import find_external_players, open_in_player
from nyaatorrent.streaming.overlay import AutoHideBar, OsdLabel, SubtitleOverlay
from nyaatorrent.streaming.server import StreamServer
from nyaatorrent.streaming.vlc_backend import (
    VlcMediaPlayer,
    VlcVideoWidget,
    uses_vlc,
    vlc_subtitle_options,
)

# Streamed data is temporary: it is deleted when the window closes.
STREAM_CACHE_DIR = Path(tempfile.gettempdir()) / "NyaaTorrent" / "streams"
# Who reads a Go engine stream (its ?client=): a newer request ends an older
# one only from the same client, so our player and an external one don't fight
PLAYER_CLIENT = "player"
EXTERNAL_CLIENT = "external"
METADATA_TIMEOUT = 120  # seconds to wait for torrent info before giving up
RECONNECT_DELAY_MS = 3000  # wait for more data before reconnecting the player
MAX_RECONNECTS = 10  # consecutive attempts before showing the error
# Fully downloaded file: the player's FFmpeg can still trip ("Demuxing failed")
# on a hiccup or a damaged spot. Reopen it a little further on, a few times.
MAX_RECOVERIES = 5  # per episode
RECOVERY_SKIP_MS = 1000
RECOVERY_DELAY_MS = 300
SEEK_STEP_MS = 10_000  # Left/Right
SEEK_SMALL_MS = 3_000  # Shift+Left/Right
SEEK_LARGE_MS = 60_000  # Ctrl+Left/Right
VOLUME_STEP = 5  # Up/Down, in percent
SAVE_PROGRESS_EVERY = 10  # status polls (500 ms each) between progress saves
PRELOAD_BEFORE_END_MS = 5 * 60_000  # start downloading the next episode then
STATUS_INTERVAL = 0.5  # seconds between stream status checks (_StatusPoller)
STALL_AFTER = 2.0  # seconds playing without the position moving: say so
MB = 1024**2

# on_progress(episode_path, episode_name, position_ms, duration_ms)
ProgressCallback = Callable[[str, str, int, int], None]

LOADING_PAGE, PLAYER_PAGE = range(2)

BUFFERING_STATES = {
    QMediaPlayer.MediaStatus.LoadingMedia,
    QMediaPlayer.MediaStatus.BufferingMedia,
    QMediaPlayer.MediaStatus.StalledMedia,
}


def _track_label(meta: QMediaMetaData, index: int) -> str:
    parts = []
    language = meta.value(QMediaMetaData.Key.Language)
    if isinstance(language, QLocale.Language) and language not in (
        QLocale.Language.AnyLanguage,
        QLocale.Language.C,
    ):
        parts.append(QLocale.languageToString(language))
    title = meta.stringValue(QMediaMetaData.Key.Title)
    if title:
        parts.append(title)
    return " - ".join(parts) or f"Track {index + 1}"


# Subtitle tracks that only cover signs/songs; full subtitles are preferred
_PARTIAL_SUBS_RE = re.compile(r"sign|song|forced", re.IGNORECASE)


def _matches_language(meta: QMediaMetaData, language: str) -> bool:
    """True if the track's language tag, or failing that its title, matches."""
    tag = meta.value(QMediaMetaData.Key.Language)
    if isinstance(tag, QLocale.Language) and QLocale.languageToString(tag) == language:
        return True
    return language.lower() in meta.stringValue(QMediaMetaData.Key.Title).lower()


def _find_track(
    tracks: list[QMediaMetaData], language: str | None, prefer_full: bool = False
) -> int | None:
    """Index of the first track in `language` (any language if None).

    With prefer_full, tracks titled like "Signs & Songs" lose to full ones.
    """
    matches = [
        i
        for i, meta in enumerate(tracks)
        if language is None or _matches_language(meta, language)
    ]
    if prefer_full:
        full = [
            i
            for i in matches
            if not _PARTIAL_SUBS_RE.search(
                tracks[i].stringValue(QMediaMetaData.Key.Title)
            )
        ]
        matches = full or matches
    return matches[0] if matches else None


# ASS/SSA subtitles: {...} override blocks ({\\i1}, {\\pos(..)}, {\\p1} drawings)
_ASS_BLOCK_RE = re.compile(r"(\{[^}]*\})")
_ASS_DRAWING_RE = re.compile(r"\\p([0-9]+)")


def clean_subtitle_text(text: str) -> str:
    """Plain text from an ASS/SSA subtitle line.

    Qt's FFmpeg backend has no ASS renderer and shows the styling tags
    literally ({\\i1}...{\\i0}); strip them, drop vector drawings and
    turn the ASS line breaks into real ones.
    """
    if "{" not in text and "\\" not in text:
        return text
    parts = []
    drawing = False
    for chunk in _ASS_BLOCK_RE.split(text):
        if chunk.startswith("{") and chunk.endswith("}"):
            levels = _ASS_DRAWING_RE.findall(chunk)
            if levels:
                drawing = int(levels[-1]) > 0
        elif not drawing:
            parts.append(chunk)
    plain = "".join(parts)
    plain = plain.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = (line.strip() for line in plain.split("\n"))
    return "\n".join(line for line in lines if line)


class _VlcAudio:
    """The QAudioOutput calls the player makes (volume, mute), for VLC."""

    def __init__(self, player: VlcMediaPlayer) -> None:
        self._player = player
        self._volume = 1.0
        self._muted = False

    def setVolume(self, volume: float) -> None:  # noqa: N802 (QAudioOutput API)
        self._volume = volume
        self._apply()

    def setMuted(self, muted: bool) -> None:  # noqa: N802
        self._muted = muted
        self._apply()

    def isMuted(self) -> bool:  # noqa: N802
        return self._muted

    def _apply(self) -> None:
        self._player.set_volume(0.0 if self._muted else self._volume)


@dataclass(frozen=True)
class _Status:
    """What the stream is doing, collected off the GUI thread (_StatusPoller)."""

    generation: int  # PlayerView._generation it was collected for
    has_metadata: bool = False
    stats: dict[str, float] | None = None
    prebuffer: tuple[int, int, bool] | None = None  # while waiting for it
    problem: str = ""


class _StatusPoller:
    """Asks libtorrent how the stream is doing on a thread of its own.

    Every libtorrent status call waits for its network thread, and a busy
    session (a recheck, a big removal) can keep that waiting for a while: on
    the GUI thread that froze the player twice a second. PlayerView sets
    what it wants (generation, want_prebuffer, prefetch) and reads `status`.
    On libtorrent, calls that change the stream (check_health, prefetch)
    hold `lock`, which PlayerView also holds around StreamSession.select()
    (local and quick). The Go engine's stream (`background_requests`) needs
    no lock: its select() only records the choice (its requests go out on a
    thread of their own), and its calls here are engine requests that may
    take up to a timeout, which the GUI thread must never wait for.
    """

    def __init__(self, stream: StreamSession) -> None:
        self._stream = stream
        self.lock = threading.Lock()
        self._locked = not getattr(stream, "background_requests", False)
        self.status: _Status | None = None
        self.generation = 0
        self.want_prebuffer = False
        self.prefetch: VideoFile | None = None  # next episode to preload
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="player-status", daemon=True
        )
        self._thread.start()

    def wake(self) -> None:
        """Collect now instead of at the next interval."""
        self._wake.set()

    def locked(self) -> AbstractContextManager:
        """`lock` around calls that change the stream (libtorrent), or nothing
        (the Go engine: see the class docstring)."""
        return self.lock if self._locked else nullcontext()

    def stop(self) -> None:
        """Stop and wait (briefly) for a call in progress: the stream is
        closed right after."""
        self._stop.set()
        self._wake.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self._collect()
            except Exception:  # noqa: BLE001 (e.g. the handle went invalid)
                pass  # keep the last status; tried again next time
            self._wake.wait(STATUS_INTERVAL)

    def _collect(self) -> None:
        stream = self._stream
        generation = self.generation  # read first: select() is done for it
        if stream.closed:
            self._stop.set()
            return
        if not stream.has_metadata():
            self.status = _Status(generation)
            return
        if stream.file is None:
            self.status = _Status(generation, has_metadata=True)
            return
        with self.locked():
            if self._stop.is_set():
                return
            problem = stream.check_health()
            target = self.prefetch
            # (unlocked: an episode switched meanwhile wants no old prefetch)
            if target is not None and self.generation == generation:
                stream.prefetch(target)  # sets its deadlines again now and then
        prebuffer = None
        if self.want_prebuffer:
            # The Go engine's prebuffer_status() only reports the last status
            # asked (it's called on the GUI thread): ask for it here
            refresh = getattr(stream, "refresh_prebuffer_status", None)
            prebuffer = refresh() if refresh is not None else stream.prebuffer_status()
        self.status = _Status(generation, True, stream.stats(), prebuffer, problem)


class _VideoWidget(QVideoWidget):
    """Video output whose subtitles are drawn by the player (SubtitleOverlay).

    The player renders into `input_sink`; frames are passed on to the
    widget's own sink. Subtitle text is cleaned and handed out through
    `subtitle_changed` instead: Qt's own subtitle drawing can't be styled.
    """

    # A click toggles play/pause at once; a double click toggles it back
    # (so the state is unchanged) and switches fullscreen, like VLC.
    clicked = Signal()
    double_clicked = Signal()
    subtitle_changed = Signal(str)  # plain text, "" when none

    def __init__(self) -> None:
        super().__init__()
        # The release that ends a double click must not count as a click
        self._ignore_next_release = False
        self.input_sink = QVideoSink(self)
        self.input_sink.videoFrameChanged.connect(self._show_frame)
        self.input_sink.subtitleTextChanged.connect(self._show_subtitle)

    def _show_frame(self, frame: QVideoFrame) -> None:
        self.videoSink().setVideoFrame(frame)

    def _show_subtitle(self, text: str) -> None:
        self.subtitle_changed.emit(clean_subtitle_text(text))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._ignore_next_release:
                self._ignore_next_release = False
            else:
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()  # undo the first click's play/pause
            self._ignore_next_release = True
            self.double_clicked.emit()


class PlayerView(QWidget):
    """Streams one torrent. Call stop() before discarding it."""

    stopped = Signal()  # emitted after the user pressed Stop and it stopped
    fullscreen_changed = Signal(bool)  # the main window hides its chrome

    def __init__(
        self,
        stream: StreamSession,
        server: StreamServer,
        title: str,
        resume: dict[str, Any] | None = None,
        on_progress: ProgressCallback | None = None,
        settings: dict[str, Any] | None = None,
        keep_files: bool = False,
        start_episode: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`resume` is the saved progress for this torrent (Library.last_watched);
        `on_progress` is called regularly to save where the user is;
        `settings` holds the preferred audio/subtitle languages;
        `start_episode` is the path of the episode to play first (picked from
        the episode list) instead of where the user left off."""
        super().__init__(parent)
        self._start_episode = start_episode
        self._settings = settings if settings is not None else {}
        self._keep_files = keep_files  # leave streamed data in the cache on Stop
        # Track picked for the current episode (by preference or by the user);
        # kept when the player reconnects. Subtitle -1 means off.
        self._chosen_audio: int | None = None
        self._chosen_subtitle: int | None = None
        self._resume = resume
        self._on_progress = on_progress
        self._polls_since_save = 0

        self.stream = stream
        self._server = server
        self._url: str | None = None
        self._external_players = find_external_players()
        self._external_process: subprocess.Popen | None = None
        self._metadata_deadline = time.monotonic() + METADATA_TIMEOUT
        self._playback_error: str | None = None
        self._waiting_for_prebuffer = False
        self._resume_position: int | None = None  # seek here once media loads
        self._reconnects = 0
        self._recoveries = 0
        self._generation = 0  # bumped per episode start; stale timers check it
        self._stopped = False
        # Playing but the picture stands still (the part being played isn't
        # downloaded yet, e.g. after a seek): players don't always report it
        self._stalled = False
        self._stall_position = -1
        self._stall_since = 0.0
        self._fullscreen = False
        self._start_position = 0  # ms; where the current episode starts

        self._vlc = uses_vlc(self._settings)
        if self._vlc:
            self.player = VlcMediaPlayer(self, vlc_subtitle_options(self._settings))
            self.audio = _VlcAudio(self.player)
        else:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_loading_page())
        self.pages.addWidget(self._build_player_page())

        self.header_widget = QWidget()
        header = QHBoxLayout(self.header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        self.title_label = ElidingLabel(title)
        self.title_label.setObjectName("sectionTitle")
        header.addWidget(self.title_label, stretch=1)
        # Batch torrents: switch episodes here (hidden for single videos)
        self.episode_box = QComboBox()
        self.episode_box.setMinimumWidth(260)
        self.episode_box.setToolTip("Episode")
        self.episode_box.currentIndexChanged.connect(self._on_episode_selected)
        self.episode_box.hide()
        header.addWidget(self.episode_box)
        stop_btn = QPushButton("■ Stop")
        stop_btn.setToolTip(
            "Stop watching (the episode stays in the stream cache)"
            if keep_files
            else "Stop watching and delete the streamed data"
        )
        stop_btn.clicked.connect(self._on_stop_clicked)
        header.addWidget(stop_btn)

        self.status_label = QLabel("Connecting to peers...")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        set_role(self.status_label, "muted")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.header_widget)
        layout.addWidget(self.pages, stretch=1)
        layout.addWidget(self.status_label)

        self._osd = OsdLabel(self)
        # Qt's player: subtitles drawn in our style. VLC draws its own.
        self._subtitles: SubtitleOverlay | None = None
        if not self._vlc:
            self._subtitles = SubtitleOverlay(self, self.video, self._settings)
            self.video.subtitle_changed.connect(self._subtitles.set_text)
        self._fullscreen_bar = AutoHideBar(self)
        self._shortcuts = self._create_shortcuts()

        # libtorrent status calls run on a thread (local files need none)
        self._poller = (
            None if getattr(stream, "is_local", False) else _StatusPoller(stream)
        )
        if self._poller is None:
            self.status_label.setText("Opening the file...")

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build_loading_page(self) -> QWidget:
        self.loading_label = QLabel("Fetching torrent info...")
        self.loading_label.setTextFormat(Qt.TextFormat.PlainText)
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.setWordWrap(True)
        return self.loading_label

    def _build_player_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self._player_page_layout = layout

        self.video = VlcVideoWidget() if self._vlc else _VideoWidget()
        self.video.setStyleSheet("background: black;")
        self.video.clicked.connect(self._toggle_play)
        self.video.double_clicked.connect(self._toggle_fullscreen)
        if self._vlc:
            self.player.set_video_widget(self.video)
        else:
            self.player.setVideoSink(self.video.input_sink)
        layout.addWidget(self.video, stretch=1)

        # The controls live in their own widget so fullscreen can move them
        # into the floating auto-hide bar and back.
        self.controls_bar = QWidget()
        controls = QHBoxLayout(self.controls_bar)
        controls.setContentsMargins(0, 0, 0, 0)
        self.play_btn = self._icon_button(QStyle.StandardPixmap.SP_MediaPlay)
        self.play_btn.setToolTip("Play/pause (Space)")
        self.play_btn.clicked.connect(self._toggle_play)
        controls.addWidget(self.play_btn)
        # Batches only: shown while there is a next episode
        self.next_btn = self._icon_button(QStyle.StandardPixmap.SP_MediaSkipForward)
        self.next_btn.setToolTip("Next episode (N)")
        self.next_btn.clicked.connect(self._play_next)
        self.next_btn.hide()
        controls.addWidget(self.next_btn)

        self.position_slider = QSlider(Qt.Orientation.Horizontal)
        self.position_slider.setMinimumWidth(200)
        self.position_slider.sliderReleased.connect(
            lambda: self.player.setPosition(self.position_slider.value())
        )
        self.position_slider.sliderMoved.connect(self._show_time)
        controls.addWidget(self.position_slider, stretch=1)

        self.time_label = QLabel("0:00 / 0:00")
        controls.addWidget(self.time_label)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setToolTip("Volume")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(90)
        self.volume_slider.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.audio.setVolume(0.8)
        controls.addWidget(self.volume_slider)

        # Track pickers stay hidden until the video reports its tracks
        self.audio_box = QComboBox()
        self.audio_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.audio_box.currentIndexChanged.connect(self._on_audio_chosen)
        self.audio_box.hide()
        controls.addWidget(self.audio_box)

        self.subtitle_box = QComboBox()
        self.subtitle_box.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.subtitle_box.hide()
        if not self._external_players and not self._vlc:
            self.subtitle_box.setToolTip(
                "The built-in player shows subtitles as plain text.\n"
                "Install VLC or mpv for fully styled subtitles."
            )
        # Item 0 is "off" (track -1), item n is track n-1
        self.subtitle_box.currentIndexChanged.connect(self._on_subtitle_chosen)
        controls.addWidget(self.subtitle_box)

        self.fullscreen_btn = self._icon_button(
            QStyle.StandardPixmap.SP_TitleBarMaxButton
        )
        self.fullscreen_btn.setToolTip("Fullscreen (F or double-click; Esc to exit)")
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)
        controls.addWidget(self.fullscreen_btn)

        for name, executable in self._external_players.items():
            btn = QPushButton(f"Open in {name}")
            btn.setToolTip(f"Better subtitle support. Uses {executable}")
            btn.clicked.connect(
                lambda _checked=False, exe=executable: self._open_external(exe)
            )
            controls.addWidget(btn)
        layout.addWidget(self.controls_bar)

        self.player.durationChanged.connect(self.position_slider.setMaximum)
        self.player.durationChanged.connect(self._on_duration_known)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.tracksChanged.connect(self._fill_tracks)
        self.player.errorOccurred.connect(self._on_player_error)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        return page

    def _create_shortcuts(self) -> list[QShortcut]:
        """VLC-style keys. Window shortcuts also work while the fullscreen bar
        (a tool window of the main window) is active, so they aren't repeated
        on the bar; doing so would make every key ambiguous."""
        bindings = {
            "Space": self._toggle_play,
            "F": self._toggle_fullscreen,
            "F11": self._toggle_fullscreen,
            "Escape": lambda: self._set_fullscreen(False),
            "Right": lambda: self._seek_by(SEEK_STEP_MS),
            "Left": lambda: self._seek_by(-SEEK_STEP_MS),
            "Shift+Right": lambda: self._seek_by(SEEK_SMALL_MS),
            "Shift+Left": lambda: self._seek_by(-SEEK_SMALL_MS),
            "Ctrl+Right": lambda: self._seek_by(SEEK_LARGE_MS),
            "Ctrl+Left": lambda: self._seek_by(-SEEK_LARGE_MS),
            "Up": lambda: self._change_volume(VOLUME_STEP),
            "Down": lambda: self._change_volume(-VOLUME_STEP),
            "M": self._toggle_mute,
            "N": self._play_next,
        }
        shortcuts = []
        for key, action in bindings.items():
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(action)
            shortcut.setEnabled(False)  # enabled while the player is shown
            shortcuts.append(shortcut)
        return shortcuts

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        for shortcut in self._shortcuts:
            shortcut.setEnabled(not self._stopped)

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        # Other pages need the arrow keys and Space for themselves
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)

    def _icon_button(self, icon: QStyle.StandardPixmap) -> QPushButton:
        btn = QPushButton()
        btn.setIcon(self.style().standardIcon(icon))
        btn.setFixedWidth(44)
        btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        return btn

    # ── Stream lifecycle ──────────────────────────────────────────────────────

    def _stream_status(self) -> _Status | None:
        """The latest stream status for the current episode (None: not known
        yet). Torrents: from the poller thread; local files: asked directly
        (no libtorrent involved, so it's instant)."""
        if self._poller is None:
            prebuffer = self.stream.prebuffer_status()
            return _Status(self._generation, True, self.stream.stats(), prebuffer)
        status = self._poller.status
        if status is None or status.generation != self._generation:
            return None
        return status

    def _poll(self) -> None:
        if self.stream.closed:
            self._timer.stop()  # closed from outside (stop() wasn't called)
            return
        page = self.pages.currentIndex()
        if page == LOADING_PAGE:
            self._wait_for_metadata()
        elif page == PLAYER_PAGE:
            status = self._stream_status()
            if self._waiting_for_prebuffer:
                self._check_prebuffer(status)
            self._watch_for_stall()
            self._update_status(status)
            self._preload_next(self.player.position())
            self._polls_since_save += 1
            if self._polls_since_save >= SAVE_PROGRESS_EVERY:
                self._save_progress()

    def _watch_for_stall(self) -> None:
        """Note when playback stands still although the player says it plays."""
        position = self.player.position()
        now = time.monotonic()
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if not playing or position != self._stall_position:
            self._stall_position = position
            self._stall_since = now
            self._stalled = False
        elif now - self._stall_since >= STALL_AFTER:
            self._stalled = True

    def _wait_for_metadata(self) -> None:
        status = self._stream_status()
        if error := getattr(self.stream, "open_error", ""):  # (the Go engine)
            self._fail(f"Couldn't start the stream: {error}")
            return
        if status is None or not status.has_metadata:
            if time.monotonic() > self._metadata_deadline:
                self._fail("Couldn't get torrent info: no peers found.")
            return

        videos = self.stream.video_files()
        if not videos:
            self._fail("This torrent doesn't contain any video files.")
            return
        index, position, duration = self._resume_point(videos)
        self.episode_box.blockSignals(True)
        for video in videos:
            self.episode_box.addItem(
                f"{episode_label(video.name)}  ({video.size / 1024**2:.0f} MB)", video
            )
            self.episode_box.setItemData(
                self.episode_box.count() - 1, video.path, Qt.ItemDataRole.ToolTipRole
            )
        self.episode_box.setCurrentIndex(index)
        self.episode_box.blockSignals(False)
        self.episode_box.setVisible(len(videos) > 1)
        self._start(videos[index], position, duration)

    def _resume_point(self, videos: list[VideoFile]) -> tuple[int, int, int]:
        """(episode index, position ms, duration ms) to start at."""
        saved = self._resume
        paths = [v.path for v in videos]
        if self._start_episode in paths:
            index = paths.index(self._start_episode)
            # Picked the episode they were in the middle of: carry on from there
            if (
                saved
                and saved["episode"] == self._start_episode
                and not is_finished(saved)
            ):
                return index, saved["position"], saved["duration"]
            return index, 0, 0
        if not saved or saved["episode"] not in paths:
            return 0, 0, 0  # first time: first episode from the start
        index = paths.index(saved["episode"])
        if not is_finished(saved):
            return index, saved["position"], saved["duration"]
        # Finished that episode last time: continue with the next one
        return min(index + 1, len(videos) - 1), 0, 0

    def _on_episode_selected(self, index: int) -> None:
        video = self.episode_box.itemData(index)
        if video is not None and video != self.stream.file:
            self._start(video)

    def _start(self, video: VideoFile, position: int = 0, duration: int = 0) -> None:
        """Start (or switch to) streaming `video`, optionally at `position` ms."""
        self._save_progress()  # remember where we were in the previous episode
        self._generation += 1
        self._chosen_audio = self._chosen_subtitle = None  # new episode
        self._resume_position = None
        self.player.stop()
        if self._subtitles is not None:
            self._subtitles.set_text("")
        self.player.setSource(QUrl())
        self._server.unregister(self.stream)  # old URL stops working
        self._start_position = position
        fraction = position / duration if duration else 0.0
        if self._poller is None:
            self.stream.select(video, fraction)
        else:
            # libtorrent: not while it checks or preloads. The Go engine's
            # select() never blocks: no lock, which its status thread may
            # hold across engine requests (see _StatusPoller)
            with self._poller.locked():
                self._poller.prefetch = None
                self._poller.want_prebuffer = True
                self.stream.select(video, fraction)
                # Statuses collected from now on are about this episode
                self._poller.generation = self._generation
        self._url = self._media_url()
        self.title_label.setText(video.name)
        self.next_btn.setVisible(self._next_index() is not None)
        self.pages.setCurrentIndex(PLAYER_PAGE)
        self.position_slider.setValue(0)
        self._reconnects = 0
        self._recoveries = 0
        self._playback_error = None
        # The player gives up (FFmpeg timeout) if the first bytes take too long,
        # so only hand it the stream once its prebuffer is here (the Go engine:
        # the start; libtorrent: the start and the end).
        self._waiting_for_prebuffer = True
        self._stalled = False
        self._stall_position = -1
        # Once right away, so a warm or cached episode starts without waiting
        # for the next status (the Go engine's stream makes no request here:
        # it knows nothing yet about a file just selected, and the status
        # thread, woken below, asks for it)
        try:
            ready = self.stream.prebuffer_status()
        except RuntimeError:  # the torrent went away meanwhile
            ready = None
        first = _Status(self._generation, True, prebuffer=ready) if ready else None
        self._check_prebuffer(first)
        # Not the previous episode's line until the next status comes in
        self._update_status(first)
        if self._poller is not None:
            self._poller.wake()

    def _media_url(self) -> str | None:
        """Where the player reads the current episode: the Go engine serves
        its streams itself (stream_url), the rest goes through our server."""
        stream_url = getattr(self.stream, "stream_url", None)
        if stream_url is None:
            return self._server.register(self.stream)
        try:
            # Our requests supersede only our own: an external player on the
            # same file keeps its stream (client="external")
            return stream_url(client=PLAYER_CLIENT)
        except (RuntimeError, StreamClosedError):
            # The engine is restarting (it is never started from here, the
            # GUI thread), or the stream went away: asked again on load
            return None

    def _check_prebuffer(self, status: _Status | None) -> None:
        if status is not None and status.prebuffer and status.prebuffer[2]:
            self._waiting_for_prebuffer = False
            if self._poller is not None:
                self._poller.want_prebuffer = False
            self._load_media(self._start_position)

    def _load_media(self, position: int = 0) -> None:
        self._playback_error = None
        if hasattr(self.stream, "stream_url"):
            # The engine's URL changes if it restarted meanwhile, so an old
            # one is no use: None (restarting) waits and asks again below
            self._url = self._media_url()
        if not self._url:
            self._playback_error = "Waiting for the torrent engine..."
            generation = self._generation
            QTimer.singleShot(
                RECONNECT_DELAY_MS, self, lambda: self._reconnect(position, generation)
            )
            return
        self.player.setSource(QUrl())  # force a fresh connection
        self.player.setSource(QUrl(self._url))
        if self._vlc and position:
            # VLC opens right there (:start-time) instead of reading and
            # showing the start first, then seeking
            self._resume_position = None
            self.player.setPosition(position)
            if self._reconnects == 0 and self._recoveries == 0:
                self._osd.show_message(
                    f"Resumed at {format_time(position)}", self.video
                )
        else:
            # Qt: seek once the media has loaded (_on_media_status_changed)
            self._resume_position = position or None
        self.player.play()

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        loaded = (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        )
        if status in loaded and self._resume_position is not None:
            self.player.setPosition(self._resume_position)
            self._osd.show_message(
                f"Resumed at {format_time(self._resume_position)}", self.video
            )
            self._resume_position = None
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._save_progress(finished=True)
            if self._settings.get("auto_play_next", True):
                # After this signal: switching episodes stops the player.
                # Only if nothing else (Stop, another episode) happened first.
                generation = self._generation
                QTimer.singleShot(0, self, lambda: self._auto_next(generation))

    def _auto_next(self, generation: int) -> None:
        if generation == self._generation:
            self._play_next()

    def _preload_next(self, position: int) -> None:
        """Near the end of an episode, start downloading the next one (on the
        poller's thread: preloading changes priorities and deadlines)."""
        if self._poller is None or self._poller.prefetch is not None:
            return  # downloaded files: no need; or already preloading
        duration = self.player.duration()
        index = self._next_index()
        if (
            duration <= 0
            or index is None
            or duration - position > PRELOAD_BEFORE_END_MS
        ):
            return
        self._poller.prefetch = self.episode_box.itemData(index)

    def _next_index(self) -> int | None:
        """Index of the episode after the current one, if any."""
        index = self.episode_box.currentIndex()
        if index < 0 or index + 1 >= self.episode_box.count():
            return None
        return index + 1

    def _play_next(self) -> None:
        if self.stream.closed:
            return
        index = self._next_index()
        if index is None:
            return
        # Selecting it in the episode box starts it (see _on_episode_selected)
        self.episode_box.setCurrentIndex(index)
        self._osd.show_message(f"Next: {self.episode_box.currentText()}", self.video)

    def _save_progress(self, finished: bool = False) -> None:
        """Report the current episode and position (see Library.save_progress)."""
        self._polls_since_save = 0
        video = self.stream.file
        duration = self.player.duration()
        if not (self._on_progress and video and self._has_media() and duration > 0):
            return
        if self._resume_position is not None:
            return  # still seeking to the resume point: position isn't real yet
        position = duration if finished else self.player.position()
        if position > 0:
            self._on_progress(video.path, video.name, position, duration)

    def _fail(self, message: str) -> None:
        self._timer.stop()
        self.loading_label.setText(message)
        self.pages.setCurrentIndex(LOADING_PAGE)
        self.status_label.setText("")

    def _on_duration_known(self, duration: int) -> None:
        set_duration = getattr(self.stream, "set_duration", None)  # not local files
        if set_duration is not None:
            set_duration(duration)

    def plays_torrent(self, info_hash: str) -> bool:
        """Whether this player is streaming the torrent `info_hash`."""
        return (
            bool(info_hash)
            and getattr(self.stream, "info_hash", None) == info_hash
            and not self.stream.closed
        )

    def play_episode(self, path: str | None) -> None:
        """Switch to the episode at `path` (None: keep playing)."""
        if path is None:
            return
        for index in range(self.episode_box.count()):
            video = self.episode_box.itemData(index)
            if video is not None and PurePath(video.path) == PurePath(path):
                self.episode_box.setCurrentIndex(index)  # starts it if different
                return
        self._start_episode = path  # file list not here yet: start with it

    def cache_entry(self) -> str | None:
        """The stream's top-level name in the cache folder (None for downloads)."""
        if (entry := getattr(self.stream, "cache_entry", None)) is not None:
            return entry()  # (the Go engine: "<info hash>.go")
        if (
            getattr(self.stream, "is_local", False)
            or getattr(self.stream, "shared", False)  # in the download folder
            or self.stream.file is None
        ):
            return None
        return Path(self.stream.file.path).parts[0]

    def _update_status(self, status: _Status | None = None) -> None:
        """The line under the video: what the player is doing first (buffering,
        an error), then the download, then why it's stuck (if it is)."""
        parts = []
        if self._waiting_for_prebuffer:
            buffering = "Buffering before playback"
            if status is not None and status.prebuffer and status.prebuffer[1]:
                done, needed, _ready = status.prebuffer
                if f"{done / MB:.1f}" == f"{needed / MB:.1f}":
                    # (all but the last blocks: "16.0 of 16.0 MB" looks hung)
                    buffering += f": finishing the last of {needed / MB:.1f} MB"
                else:
                    buffering += f": {done / MB:.1f} of {needed / MB:.1f} MB"
            parts.append(buffering)
        elif self._playback_error:
            parts.append(self._playback_error)
        elif self.player.mediaStatus() in BUFFERING_STATES:
            parts.append("Buffering...")
        elif (
            self._stalled
            and status is not None
            and status.stats is not None
            and status.stats["downloaded_pct"] < 100
        ):
            parts.append("Buffering: waiting for this part to download")
        if getattr(self.stream, "is_local", False):
            parts.append("Playing from your downloads")
            self.status_label.setText(" · ".join(parts))
            return

        stats = status.stats if status is not None else None
        if stats is None:
            parts.append("Connecting to peers...")
        elif stats["downloaded_pct"] >= 100:
            parts.append("Episode fully downloaded")
        else:
            if stats["peers"]:
                parts.append(
                    f"{stats['speed_mb']:.1f} MB/s from {stats['peers']} peers "
                    f"({stats['seeds']} seeds)"
                )
            else:
                parts.append("Looking for peers...")
            parts.append(f"{stats['downloaded_pct']:.0f}% of episode downloaded")
        problem = status.problem if status is not None else ""
        if problem:  # why no data comes in (see StreamSession.check_health)
            parts.append(problem)
        elif (
            self._waiting_for_prebuffer
            and stats is not None
            and stats["peers"]
            and stats["speed_mb"] < 0.01
        ):
            parts.append("waiting for peers to send data")
        self.status_label.setText(" · ".join(parts))

    # ── Playback controls ─────────────────────────────────────────────────────

    def _has_media(self) -> bool:
        on_player = self.pages.currentIndex() == PLAYER_PAGE
        return on_player and not self.player.source().isEmpty()

    def _toggle_play(self) -> None:
        if not self._has_media():
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self._osd.show_message("Paused", self.video)
        else:
            self.player.play()
            self._osd.show_message("Playing", self.video)

    def _seek_by(self, delta_ms: int) -> None:
        if not self._has_media():
            return
        duration = self.player.duration()
        if duration <= 0:
            return
        target = min(max(0, self.player.position() + delta_ms), duration)
        self.player.setPosition(target)
        sign = "+" if delta_ms > 0 else "-"
        self._osd.show_message(
            f"{sign}{abs(delta_ms) // 1000}s   "
            f"{format_time(target)} / {format_time(duration)}",
            self.video,
        )

    def _change_volume(self, delta: int) -> None:
        self.volume_slider.setValue(self.volume_slider.value() + delta)  # clamps
        self.audio.setMuted(False)
        self._osd.show_message(f"Volume {self.volume_slider.value()}%", self.video)

    def _toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())
        volume = f"Volume {self.volume_slider.value()}%"
        text = "Muted" if self.audio.isMuted() else volume
        self._osd.show_message(text, self.video)

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        icon = (
            QStyle.StandardPixmap.SP_MediaPause
            if playing
            else QStyle.StandardPixmap.SP_MediaPlay
        )
        self.play_btn.setIcon(self.style().standardIcon(icon))

    def _on_position_changed(self, position: int) -> None:
        if position > 0 and self._resume_position is None:
            self._reconnects = 0  # playing fine again
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position)
            self._show_time(position)

    def _show_time(self, position: int) -> None:
        duration = format_time(self.player.duration())
        self.time_label.setText(f"{format_time(position)} / {duration}")

    def _fill_tracks(self) -> None:
        audio_tracks = self.player.audioTracks()
        if self._chosen_audio is None or self._chosen_audio >= len(audio_tracks):
            self._chosen_audio = self._preferred_audio(audio_tracks)
        self.audio_box.blockSignals(True)
        self.audio_box.clear()
        for i, meta in enumerate(audio_tracks):
            self.audio_box.addItem(f"Audio: {_track_label(meta, i)}")
        self.audio_box.setCurrentIndex(self._chosen_audio)
        self.audio_box.blockSignals(False)
        self.audio_box.setVisible(len(audio_tracks) > 1)
        if audio_tracks:
            self.player.setActiveAudioTrack(self._chosen_audio)

        subtitle_tracks = self.player.subtitleTracks()
        if self._chosen_subtitle is None or self._chosen_subtitle >= len(
            subtitle_tracks
        ):
            self._chosen_subtitle = self._preferred_subtitle(subtitle_tracks)
        self.subtitle_box.blockSignals(True)
        self.subtitle_box.clear()
        self.subtitle_box.addItem("Subtitles: off")
        for i, meta in enumerate(subtitle_tracks):
            self.subtitle_box.addItem(f"Subs: {_track_label(meta, i)}")
        self.subtitle_box.setCurrentIndex(self._chosen_subtitle + 1)
        self.subtitle_box.blockSignals(False)
        self.subtitle_box.setVisible(bool(subtitle_tracks))
        self.player.setActiveSubtitleTrack(self._chosen_subtitle)

    def apply_track_preferences(self) -> None:
        """Re-pick audio/subtitles after the language settings changed."""
        self._chosen_audio = self._chosen_subtitle = None
        if self._has_media():
            self._fill_tracks()

    def _preferred_audio(self, tracks: list[QMediaMetaData]) -> int:
        language = self._settings.get("audio_language", AUDIO_FILE_DEFAULT)
        if language != AUDIO_FILE_DEFAULT:
            index = _find_track(tracks, language)
            if index is not None:
                return index
        return max(0, self.player.activeAudioTrack())

    def _preferred_subtitle(self, tracks: list[QMediaMetaData]) -> int:
        language = self._settings.get("subtitle_language", SUBTITLES_FIRST)
        if not tracks or language == SUBTITLES_OFF:
            return -1
        if language != SUBTITLES_FIRST:
            index = _find_track(tracks, language, prefer_full=True)
            if index is not None:
                return index
        # No preference (or no match): first full subtitle track
        index = _find_track(tracks, None, prefer_full=True)
        return index if index is not None else 0

    def _on_audio_chosen(self, index: int) -> None:
        self._chosen_audio = index
        self.player.setActiveAudioTrack(index)

    def _on_subtitle_chosen(self, index: int) -> None:
        self._chosen_subtitle = index - 1  # item 0 is "off"
        self.player.setActiveSubtitleTrack(index - 1)

    def _on_player_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        if self.stream.closed or not self._has_media():
            return  # stopped or switching: the old media's error doesn't matter
        status = self._stream_status()
        if status is not None and status.stats is not None:
            fully_downloaded = status.stats["downloaded_pct"] >= 100
        else:  # no status yet: ask (rare, only on an error)
            try:
                fully_downloaded = self.stream.stats()["downloaded_pct"] >= 100
            except RuntimeError:
                fully_downloaded = False
        generation = self._generation
        if self._reconnects < MAX_RECONNECTS and not fully_downloaded:
            # Usually a timeout while the needed part is still downloading
            # (e.g. after a seek): give it time, then reconnect where we were.
            # (Fully downloaded, waiting can't help: a real error.)
            self._reconnects += 1
            position = self._resume_position or self.player.position()
            self._playback_error = "Waiting for data, reconnecting..."
            self._update_status(status)
            QTimer.singleShot(
                RECONNECT_DELAY_MS, self, lambda: self._reconnect(position, generation)
            )
            return
        if fully_downloaded and self._recoveries < MAX_RECOVERIES:
            self._recoveries += 1
            position = (self._resume_position or self.player.position()) + (
                RECOVERY_SKIP_MS
            )
            self._playback_error = f"Playback error ({message}), recovering..."
            self._update_status(status)
            QTimer.singleShot(
                RECOVERY_DELAY_MS, self, lambda: self._reconnect(position, generation)
            )
            return
        hint = " Try 'Open in VLC/mpv'." if self._external_players else ""
        self._playback_error = f"Playback error: {message}.{hint}"
        self._update_status(status)

    def _reconnect(self, position: int, generation: int) -> None:
        # Skip if stopped, or if the user switched episode in the meantime
        if not self.stream.closed and generation == self._generation:
            self._load_media(position)

    def _toggle_fullscreen(self) -> None:
        self._set_fullscreen(not self._fullscreen)

    def paintEvent(self, event: QPaintEvent) -> None:
        # Fullscreen: black behind the video, so an edge it doesn't cover
        # (size rounding of the native video window) isn't a light line
        if self._fullscreen:
            QPainter(self).fillRect(self.rect(), QColor("black"))
        else:
            super().paintEvent(event)

    def _set_fullscreen(self, on: bool) -> None:
        if on == self._fullscreen or (on and self.pages.currentIndex() != PLAYER_PAGE):
            return
        self._fullscreen = on
        self.fullscreen_changed.emit(on)  # main window goes (or leaves) fullscreen
        self.header_widget.setVisible(not on)
        self.status_label.setVisible(not on)
        self.update()  # black background (see paintEvent) on or off
        icon = (
            QStyle.StandardPixmap.SP_TitleBarNormalButton
            if on
            else QStyle.StandardPixmap.SP_TitleBarMaxButton
        )
        self.fullscreen_btn.setIcon(self.style().standardIcon(icon))
        if on:
            self._player_page_layout.removeWidget(self.controls_bar)
            self._fullscreen_bar.start(
                self.controls_bar,
                self.window().screen().geometry(),
                cursor_widgets=[self.window(), self.video],
            )
        else:
            self._fullscreen_bar.stop()
            self._player_page_layout.addWidget(self.controls_bar)
            self.controls_bar.show()

    def _open_external(self, executable: str) -> None:
        url = self._url
        if hasattr(self.stream, "stream_url"):
            # The Go engine: a URL of its own, so the external player's
            # requests and ours don't end each other's streams
            try:
                url = self.stream.stream_url(client=EXTERNAL_CLIENT)
            except (RuntimeError, StreamClosedError):
                url = None  # restarting, or no episode yet
        if not url:
            return
        self.player.pause()
        try:
            self._external_process = open_in_player(executable, url)
        except OSError as exc:
            QMessageBox.warning(self, "Error", f"Couldn't start the player:\n{exc}")

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def _on_stop_clicked(self) -> None:
        if self.stop():
            self.stopped.emit()

    def stop(self) -> bool:
        """Stop playback and streaming. Returns False if the user cancelled.
        Safe to call again (e.g. Stop, then closing the window)."""
        if self._stopped:
            return True
        if (
            not self.stream.closed
            and self._external_process
            and self._external_process.poll() is None
        ):
            reply = QMessageBox.question(
                self,
                "Stop streaming?",
                "An external player is still playing this video. "
                "Stopping ends its stream too. Stop anyway?",
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
        self._stopped = True
        self._save_progress()
        self._timer.stop()
        for shortcut in self._shortcuts:  # no more keys for a released player
            shortcut.setEnabled(False)
        self.controls_bar.setEnabled(False)
        self._generation += 1  # pending reconnects and auto-next see this
        self._set_fullscreen(False)
        self._osd.hide()
        if self._subtitles is not None:
            self._subtitles.detach()  # stops following the main window
        self.player.stop()
        self.player.setSource(QUrl())
        # Late events (VLC's arrive queued from its threads) must not reach
        # the handlers once the player is released and the stream closed
        self.player.blockSignals(True)
        if self._vlc:
            self.player.release()
        self._server.unregister(self.stream)
        if self._poller is not None:
            self._poller.stop()  # before close(): no status calls on a gone handle
        self.stream.close(delete_files=not self._keep_files)
        return True
