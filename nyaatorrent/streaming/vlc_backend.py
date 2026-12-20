"""libVLC as the player's engine: plays nearly everything Qt's player can't
(10-bit H.264, TrueHD/DTS audio, styled ASS subtitles drawn by libass).

VlcMediaPlayer mimics the part of QMediaPlayer that PlayerView uses (same
signals, methods and enums), so the player's controls, shortcuts, track menus,
resume and auto-next work unchanged with either engine.

libVLC is looked up in a "vlc" folder next to the app (the build bundles one;
see scripts/fetch_vlc.py), then in a normal VLC install. Without it the app
uses Qt's player.
"""

from __future__ import annotations

import atexit
import ctypes
import itertools
import os
import re
import sys
import tempfile
import time
import weakref
from pathlib import Path
from typing import Any

from PySide6.QtCore import QLocale, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtMultimedia import QMediaMetaData, QMediaPlayer
from PySide6.QtWidgets import QWidget

NETWORK_CACHE_MS = 3000  # torrent data comes in bursts: keep a little in hand
POSITION_POLL_MS = 250
AUDIO_RETRY_DELAY_MS = 1000
# Checks of "is audio really playing?" (AUDIO_RETRY_DELAY_MS apart) after VLC
# logged an audio output failure, before giving up without reopening
AUDIO_CHECKS = 20
REOPEN_SETTLE_S = 5.0  # longest the reopened media may take to reach its start
START_HOLD_S = 10.0  # play() to Playing: the position doesn't go backwards
PLAYING_HOLD_S = 1.0  # nor for this long after Playing is first reported
_vlc: Any = None  # the python-vlc module, once loaded
_load_error: str | None = None

# libVLC's error messages (their printf formats) that the player reacts to.
# The d3d11va decoder runs out of surfaces (HEVC and H.264 alike: VLC 3 gets a
# too small surface pool from a video window it doesn't own): frames are lost
# until the media is reopened with software decoding.
_HW_FAILED = b"hardware acceleration picture allocation failed"
# No audio device could be opened for this media (device busy, unplugged or
# switching): the video plays silently unless the media is reopened. VLC also
# logs it on its way to a working output (e.g. trying a format the device
# won't take while it opens a TrueHD/AC3 track, then decoding to PCM), so it
# only counts once video plays and audio doesn't (see _check_audio).
_AUDIO_FAILED = b"failed to create audio output"
LOG_POLL_MS = 500
LOG_ROTATE_BYTES = 4 * 1024 * 1024  # a log file this big starts over
_LOG_PREFIX = "nyaatorrent-vlc-"
_IONBF = 4  # setvbuf: unbuffered, so every message is readable at once
_STATE_ENDED, _STATE_ERROR = 6, 7  # libvlc_state_t
# Software decoding unless NYAATORRENT_VLC_HW=1: VLC's D3D11VA decoding loses
# frames on some GPUs (see _HW_FAILED), and any recent CPU decodes 1080p H.264
# and HEVC easily. With hardware decoding on, a failure switches to software
# for the rest of the session.
_software_decoding = os.environ.get("NYAATORRENT_VLC_HW") != "1"
_live_players: weakref.WeakSet[VlcMediaPlayer] = weakref.WeakSet()
_crt: Any = None  # libVLC's C runtime (msvcrt), for its log file
_log_ids = itertools.count(1)


def _candidate_dirs() -> list[Path]:
    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    dirs = [
        here / "vlc",
        Path(sys.executable).parent / "vlc",
        Path(__file__).resolve().parents[2] / "vendor" / "vlc",  # running from source
    ]
    if custom := os.environ.get("NYAATORRENT_VLC_DIR"):
        dirs.insert(0, Path(custom))
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if base := os.environ.get(env):
            dirs.append(Path(base) / "VideoLAN" / "VLC")
    return dirs


def vlc_module() -> Any:
    """The python-vlc module with libVLC loaded, or None if VLC isn't found."""
    global _vlc, _load_error
    if _vlc is not None or _load_error is not None:
        return _vlc
    folder = next((d for d in _candidate_dirs() if (d / "libvlc.dll").is_file()), None)
    if folder is None:
        _load_error = "VLC not found"
        return None
    os.environ["PYTHON_VLC_LIB_PATH"] = str(folder / "libvlc.dll")
    os.environ["PYTHON_VLC_MODULE_PATH"] = str(folder / "plugins")
    try:
        os.add_dll_directory(str(folder))
        import vlc  # noqa: PLC0415 (needs the paths above first)

        _vlc = vlc
    except (ImportError, OSError) as exc:
        _load_error = str(exc)
    return _vlc


def vlc_available() -> bool:
    return vlc_module() is not None


def uses_vlc(settings: dict[str, Any]) -> bool:
    """Whether the player should use VLC: chosen in Settings and found."""
    from nyaatorrent.gui.settings import PLAYER_VLC  # noqa: PLC0415

    return settings.get("video_player", PLAYER_VLC) == PLAYER_VLC and vlc_available()


def vlc_subtitle_options(_settings: dict[str, Any] | None = None) -> list[str]:
    """libVLC options for the one subtitle style: white, bold, thick black
    outline, no box. They style plain-text subtitles (SRT and the like); ASS
    subtitles keep the release's own look."""
    return [
        "--sub-text-scale=115",
        "--freetype-font=Segoe UI",
        "--freetype-bold",
        "--freetype-color=16777215",
        "--freetype-outline-color=0",
        "--freetype-outline-opacity=255",
        "--freetype-outline-thickness=6",
        "--freetype-background-opacity=0",
        "--freetype-shadow-opacity=0",
    ]


def _c_runtime() -> Any:
    """libVLC's C runtime (it's built against msvcrt): its log FILE must come
    from the same runtime. A private handle, so these argtypes stay ours."""
    global _crt
    if _crt is None:
        crt = ctypes.CDLL("msvcrt")
        crt._wfopen.restype = ctypes.c_void_p
        crt._wfopen.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        crt.setvbuf.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_size_t,
        ]
        crt.fclose.argtypes = [ctypes.c_void_p]
        _crt = crt
        # Logs left by a session that crashed (the open ones of other running
        # sessions can't be deleted and stay)
        for stale in Path(tempfile.gettempdir()).glob(f"{_LOG_PREFIX}*.log"):
            try:
                stale.unlink()
            except OSError:
                pass
    return _crt


class _VlcLog:
    """libVLC's messages, written by libVLC itself into a temporary file that
    the GUI thread reads.

    No Python log callback (libvlc_log_set): it runs on VLC's threads for every
    message and needs the GIL, and one of those threads owns VLC's video
    window. Qt touching that window while holding the GIL (showing, moving or
    resizing the player, fullscreen) waits for the window's thread, which waits
    for the GIL: the whole app hangs. Writing the file involves no Python."""

    def __init__(self, instance: Any) -> None:
        self._instance = instance
        self._fp: int | None = None  # the C FILE* libVLC writes to
        self._reader: Any = None
        self._path: Path | None = None
        self._pending = b""  # a line not yet complete

    def start(self) -> bool:
        """Log into a new file (replacing the current one). False if it
        couldn't be created: libVLC then keeps its current logger."""
        path = Path(tempfile.gettempdir()) / (
            f"{_LOG_PREFIX}{os.getpid()}-{next(_log_ids)}.log"
        )
        crt = _c_runtime()
        fp = crt._wfopen(str(path), "wb")
        if not fp:
            return False
        try:
            reader = path.open("rb")
        except OSError:
            crt.fclose(fp)
            path.unlink(missing_ok=True)
            return False
        crt.setvbuf(fp, None, _IONBF, 0)
        # Replaces the previous logger, waiting out messages being written
        self._instance.log_set_file(ctypes.cast(fp, _vlc.FILE_ptr))
        old = (self._fp, self._reader, self._path)
        self._fp, self._reader, self._path = fp, reader, path
        self._pending = b""
        self._discard(*old)
        return True

    def read_lines(self) -> list[bytes]:
        """The complete messages written since the last call."""
        if self._reader is None:
            return []
        try:
            data = self._reader.read()
        except OSError:
            return []
        if not data:
            return []
        lines = (self._pending + data).split(b"\n")
        self._pending = lines.pop()
        if self._reader.tell() > LOG_ROTATE_BYTES:
            self.start()
        return lines

    def close(self) -> None:
        """Stop logging (no message is written after this) and delete the
        file. libVLC falls back to its console logger, silent with --quiet."""
        if self._fp is not None:
            self._instance.log_unset()
        self._discard(self._fp, self._reader, self._path)
        self._fp = self._reader = self._path = None

    @staticmethod
    def _discard(fp: int | None, reader: Any, path: Path | None) -> None:
        if reader is not None:
            reader.close()
        if fp is not None:
            _c_runtime().fclose(fp)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def audio_retry_decision(
    stats: tuple[int, int] | None,
    previous: tuple[int, int] | None,
    checks_left: int,
) -> tuple[str, tuple[int, int] | None]:
    """What to do about a logged audio output failure, from the media's
    (pictures displayed, audio buffers played) now and at the previous check
    (None before the first one with video). The counts add up over the whole
    media, so only how they moved between two checks says anything: audio
    that played before the failure (a device unplugged mid-episode) doesn't
    count.

    "wait" while video hasn't started or has stalled (no sign either way) and
    on the first check with video, "ok" when audio buffers played since the
    previous check, "reopen" when pictures did and audio didn't, "give_up"
    when out of checks or VLC has no statistics. Returns the decision and the
    counts to compare the next check against."""
    if stats is None or checks_left <= 0:
        return "give_up", previous
    pictures, abuffers = stats
    if pictures <= 0:
        return "wait", None  # nothing shown yet
    if previous is None:
        return "wait", stats
    if abuffers > previous[1]:
        return "ok", stats
    if pictures <= previous[0]:
        return "wait", stats  # video stalled too (buffering)
    return "reopen", stats


@atexit.register
def _stop_logging() -> None:
    # Players never released: close their log files so they're deleted
    for player in list(_live_players):
        try:
            player._unset_log()
        except RuntimeError:  # its Qt side is already deleted: just the log
            if player._log is not None:
                player._log.close()


class VlcVideoWidget(QWidget):
    """A native window VLC draws the video (and its subtitles) into. Same
    signals as the Qt player's video widget; VLC's mouse handling is off so
    clicks reach Qt (click: play/pause, double click: fullscreen)."""

    clicked = Signal()
    double_clicked = Signal()
    subtitle_changed = Signal(str)  # never emitted: VLC draws its subtitles

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.input_sink = None
        self._ignore_next_release = False

    def paintEvent(self, _event: QPaintEvent) -> None:
        # Black until (and between) VLC's frames; VLC draws in its own child
        # window on top. Opaque, so without this the page behind showed through.
        QPainter(self).fillRect(self.rect(), QColor("black"))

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


# VLC event types -> what they mean here (python-vlc EventType values)
_OPENING, _BUFFERING, _PLAYING, _PAUSED, _STOPPED, _END, _ERROR = range(7)
_LENGTH, _TRACKS = 7, 8


class VlcMediaPlayer(QObject):
    """The QMediaPlayer API subset PlayerView uses, backed by libVLC."""

    durationChanged = Signal(int)
    positionChanged = Signal(int)
    playbackStateChanged = Signal(QMediaPlayer.PlaybackState)
    mediaStatusChanged = Signal(QMediaPlayer.MediaStatus)
    errorOccurred = Signal(QMediaPlayer.Error, str)
    tracksChanged = Signal()
    _event = Signal(int, float)  # from VLC's threads, handled on the GUI thread

    def __init__(self, parent: QObject, options: list[str]) -> None:
        super().__init__(parent)
        vlc = vlc_module()
        # --quiet: the console logger (and FFmpeg's own stderr output) silent;
        # VLC's messages go to a log file instead (see _VlcLog)
        # Tests: NYAATORRENT_NO_AUDIO=1 plays into a dummy audio output. (Never
        # mute tests with the volume: VLC applies volume and mute to Windows'
        # per-app session, which Windows remembers for python.exe, so the real
        # app would start silent)
        no_audio = os.environ.get("NYAATORRENT_NO_AUDIO") == "1"
        silent = ["--aout=adummy"] if no_audio else []
        self._instance = vlc.Instance(
            ["--quiet", "--no-video-title-show", *silent, *options]
        )
        self._log: _VlcLog | None = _VlcLog(self._instance)
        try:
            if not self._log.start():
                self._log = None
        except OSError:
            self._log = None
        _live_players.add(self)
        self._mp = self._instance.media_player_new()
        self._mp.video_set_mouse_input(False)
        self._mp.video_set_key_input(False)
        self._source = QUrl()
        self._state = QMediaPlayer.PlaybackState.StoppedState
        self._status = QMediaPlayer.MediaStatus.NoMedia
        self._duration = 0
        self._last_position = 0
        self._started = False  # play() called for this source yet
        self._loaded = False  # reported LoadedMedia for this source yet
        # After release() libVLC's objects are freed: touching them is an
        # access violation (events queued from VLC's threads still arrive)
        self._released = False
        self._volume = 100
        self._audio: list[tuple[int, QMediaMetaData]] = []
        self._subs: list[tuple[int, QMediaMetaData]] = []
        # Reopening the media in place (software decoding, audio retry): the
        # stop and reload aren't reported, so PlayerView sees one playback
        self._software = _software_decoding
        self._restarting = False
        self._restart_paused = False
        self._restart_tracks: tuple[int, int] | None = None  # (audio, subtitle)
        self._restart_seek: int | None = None  # a seek made while reopening
        # Reopened: VLC reports 0 until it reaches the start position, so the
        # position stays put until then (or REOPEN_SETTLE_S)
        self._settle_target: int | None = None
        self._settle_deadline = 0.0
        # Starting: VLC's clock jumps back to 0 once as playback begins, so
        # the position doesn't go backwards until then (see position)
        self._hold_until = 0.0
        self._audio_retried = False  # for this source
        self._source_id = 0  # bumped per setSource; stale retries check it
        self._event.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        events = self._mp.event_manager()
        mapping = {
            vlc.EventType.MediaPlayerOpening: _OPENING,
            vlc.EventType.MediaPlayerBuffering: _BUFFERING,
            vlc.EventType.MediaPlayerPlaying: _PLAYING,
            vlc.EventType.MediaPlayerPaused: _PAUSED,
            vlc.EventType.MediaPlayerStopped: _STOPPED,
            vlc.EventType.MediaPlayerEndReached: _END,
            vlc.EventType.MediaPlayerEncounteredError: _ERROR,
            vlc.EventType.MediaPlayerLengthChanged: _LENGTH,
            vlc.EventType.MediaPlayerESAdded: _TRACKS,
            vlc.EventType.MediaPlayerESDeleted: _TRACKS,
        }
        for vlc_type, kind in mapping.items():
            events.event_attach(vlc_type, self._forward, kind)
        self._attached = list(mapping)
        self._poll = QTimer(self)
        self._poll.setInterval(POSITION_POLL_MS)
        self._poll.timeout.connect(self._emit_position)
        # Tracks arrive one by one: report them once they've settled
        self._tracks_timer = QTimer(self)
        self._tracks_timer.setSingleShot(True)
        self._tracks_timer.setInterval(300)
        self._tracks_timer.timeout.connect(self._refresh_tracks)
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(LOG_POLL_MS)
        self._log_timer.timeout.connect(self._read_log)
        if self._log is not None:
            self._log_timer.start()

    def _forward(self, event: Any, kind: int) -> None:  # on a VLC thread
        value = 0.0
        if kind == _BUFFERING:
            value = float(event.u.new_cache)
        self._event.emit(kind, value)

    # ── VLC's log ────────────────────────────────────────────────────────────

    def _read_log(self) -> None:
        if self._log is None:
            return
        for line in self._log.read_lines():
            if line.startswith((_HW_FAILED, _AUDIO_FAILED)):
                self._on_log(line)

    def _drain_log(self) -> None:
        # The stopped media's messages: not this source's problems
        if self._log is not None:
            self._log.read_lines()

    def _unset_log(self) -> None:
        self._log_timer.stop()
        if self._log is not None:
            self._log.close()
            self._log = None

    def _on_log(self, fmt: bytes) -> None:
        if self._released or self._source.isEmpty() or self._restarting:
            return
        if fmt.startswith(_HW_FAILED) and not self._software:
            print(
                "[vlc] hardware decoding failed: continuing in software",
                file=sys.stderr,
            )
            self._use_software_decoding()
            self._reopen()
        elif fmt.startswith(_AUDIO_FAILED) and not self._audio_retried:
            # Often brief (the device was busy or switching): reopen once, but
            # only if audio really isn't playing. Reopening stops the video
            # (black) and loads it again, so a needless one looks like the
            # episode restarting a second in.
            self._audio_retried = True
            self._schedule_audio_check(self._source_id, AUDIO_CHECKS, None)

    def _use_software_decoding(self) -> None:
        global _software_decoding
        self._software = _software_decoding = True  # later episodes too

    def _schedule_audio_check(
        self, source_id: int, checks_left: int, previous: tuple[int, int] | None
    ) -> None:
        QTimer.singleShot(
            AUDIO_RETRY_DELAY_MS,
            self,
            lambda: self._check_audio(source_id, checks_left, previous),
        )

    def _check_audio(
        self, source_id: int, checks_left: int, previous: tuple[int, int] | None
    ) -> None:
        """After an audio output failure in VLC's log: reopen the media once
        if video plays but audio doesn't (see audio_retry_decision)."""
        if self._released or source_id != self._source_id:
            return  # another source
        if self._state == QMediaPlayer.PlaybackState.StoppedState:
            return
        if self._restarting or self._state != QMediaPlayer.PlaybackState.PlayingState:
            # Paused or reopening: nothing to measure; look again later
            if checks_left > 0:
                self._schedule_audio_check(source_id, checks_left - 1, None)
            return
        decision, previous = audio_retry_decision(
            self._media_stats(), previous, checks_left
        )
        if decision == "reopen":
            self._reopen()
        elif decision == "wait":
            self._schedule_audio_check(source_id, checks_left - 1, previous)

    def _media_stats(self) -> tuple[int, int] | None:
        """(pictures displayed, audio buffers played) of the current media,
        None if VLC has no statistics for it."""
        media = self._mp.get_media()
        if media is None:
            return None
        try:
            stats = vlc_module().MediaStats()
            if not media.get_stats(stats):
                return None
            return stats.displayed_pictures, stats.played_abuffers
        finally:
            media.release()

    def _reopen(self) -> None:
        """Reopen the current media where it is, with the same tracks, without
        reporting the stop and reload (so PlayerView keeps its state)."""
        if self._released or self._source.isEmpty() or self._restarting:
            return
        position = self.position()
        self._restart_paused = self._state == QMediaPlayer.PlaybackState.PausedState
        self._restart_tracks = (self._mp.audio_get_track(), self._mp.video_get_spu())
        self._restarting = True
        self._mp.stop()
        self._drain_log()
        self._open(self._source, position)
        self._mp.play()

    # ── Video output ─────────────────────────────────────────────────────────

    def set_video_widget(self, widget: QWidget) -> None:
        if not self._released:
            self._mp.set_hwnd(int(widget.winId()))

    def setVideoSink(self, _sink: object) -> None:  # noqa: N802 (QMediaPlayer API)
        pass  # VLC draws into the video widget's window

    def setAudioOutput(self, _output: object) -> None:  # noqa: N802
        pass  # see set_volume

    def set_volume(self, volume: float) -> None:
        self._volume = round(volume * 100)
        if not self._released:
            self._apply_volume()

    def _apply_volume(self) -> None:
        # VLC turns its mute on at volume 0 and doesn't turn it off when the
        # volume goes up again (and Windows remembers that mute for the app)
        self._mp.audio_set_mute(self._volume == 0)
        self._mp.audio_set_volume(self._volume)

    def setPlaybackRate(self, rate: float) -> None:  # noqa: N802
        if not self._released:
            self._mp.set_rate(rate)

    # ── Source and transport ─────────────────────────────────────────────────

    def source(self) -> QUrl:
        return self._source

    def setSource(self, url: QUrl) -> None:  # noqa: N802
        if self._released:
            return
        self._mp.stop()
        self._drain_log()
        self._source = QUrl(url)
        self._source_id += 1
        self._started = False
        self._loaded = False
        self._restarting = False
        self._restart_tracks = None
        self._restart_seek = None
        self._settle_target = None
        self._hold_until = 0.0
        self._audio_retried = False
        self._duration = 0
        self._last_position = 0
        self._audio, self._subs = [], []
        if url.isEmpty():
            self._mp.set_media(None)
            self._set_status(QMediaPlayer.MediaStatus.NoMedia)
        else:
            self._open(url)
            self._set_status(QMediaPlayer.MediaStatus.LoadingMedia)
        self._set_state(QMediaPlayer.PlaybackState.StoppedState)

    def _open(self, url: QUrl, start_ms: int = 0) -> None:
        # FullyEncoded: plain toString() decodes %20 back to a space, and VLC
        # rejects an http MRL with raw spaces as an invalid URL
        encoded = url.toString(QUrl.ComponentFormattingOption.FullyEncoded)
        media = self._instance.media_new(encoded)
        media.add_option(f":network-caching={NETWORK_CACHE_MS}")
        media.add_option(":file-caching=1000")
        if self._software:
            media.add_option(":avcodec-hw=none")
        if start_ms > 0:
            media.add_option(f":start-time={start_ms / 1000:.3f}")
        self._mp.set_media(media)
        media.release()

    def play(self) -> None:
        if self._released or self._source.isEmpty():
            return
        if self._mp.get_state().value in (_STATE_ENDED, _STATE_ERROR):
            # VLC 3 ignores play() once the media ended: start it again, from
            # a position chosen since (the seek bar) or from the beginning
            position = self._last_position
            start = position if 0 < position < self._duration - 1000 else 0
            self._mp.stop()
            self._drain_log()
            self._open(self._source, start)
            self._last_position = start
            self._started = False
        if not self._started:
            self._hold_until = time.monotonic() + START_HOLD_S
        self._started = True
        self._mp.play()  # also resumes when paused
        self._poll.start()

    def pause(self) -> None:
        if not self._released:
            self._mp.set_pause(1)

    def stop(self) -> None:
        if self._released:
            return
        self._restarting = False
        self._mp.stop()
        self._poll.stop()
        self._set_state(QMediaPlayer.PlaybackState.StoppedState)

    def playbackState(self) -> QMediaPlayer.PlaybackState:  # noqa: N802
        return self._state

    def mediaStatus(self) -> QMediaPlayer.MediaStatus:  # noqa: N802
        return self._status

    def position(self) -> int:
        if self._released or self._restarting:
            return self._last_position
        now = self._mp.get_time()
        if now is None or now < 0:
            return self._last_position
        if now < self._last_position and time.monotonic() < self._hold_until:
            return self._last_position
        if self._settle_target is not None:
            settled = abs(now - self._settle_target) < 2000
            if not settled and time.monotonic() < self._settle_deadline:
                return self._last_position
            self._settle_target = None
        self._last_position = now
        return self._last_position

    def duration(self) -> int:
        return self._duration

    def setPosition(self, position: int) -> None:  # noqa: N802
        if self._released:
            return
        if self._restarting:  # applied once the reopened media plays
            self._restart_seek = int(position)
        elif not self._started and not self._source.isEmpty():
            # Not playing yet (VLC would ignore the seek): start there, without
            # first reading (and showing) the beginning
            self._open(self._source, int(position))
        else:
            self._mp.set_time(int(position))
            if self._settle_target is not None:
                self._settle_target = int(position)
        self._last_position = int(position)
        self.positionChanged.emit(int(position))

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._poll.stop()
        self._tracks_timer.stop()
        events = self._mp.event_manager()
        for vlc_type in self._attached:
            events.event_detach(vlc_type)  # no more events queued from here
        self._mp.stop()
        self._unset_log()
        _live_players.discard(self)
        self._mp.release()
        self._instance.release()

    # ── Tracks ───────────────────────────────────────────────────────────────

    def audioTracks(self) -> list[QMediaMetaData]:  # noqa: N802
        return [meta for _id, meta in self._audio]

    def subtitleTracks(self) -> list[QMediaMetaData]:  # noqa: N802
        return [meta for _id, meta in self._subs]

    def activeAudioTrack(self) -> int:  # noqa: N802
        if self._released:
            return -1
        current = self._mp.audio_get_track()
        ids = [track_id for track_id, _meta in self._audio]
        return ids.index(current) if current in ids else -1

    def setActiveAudioTrack(self, index: int) -> None:  # noqa: N802
        if not self._released and 0 <= index < len(self._audio):
            self._mp.audio_set_track(self._audio[index][0])

    def setActiveSubtitleTrack(self, index: int) -> None:  # noqa: N802
        if self._released:
            return
        track = self._subs[index][0] if 0 <= index < len(self._subs) else -1
        self._mp.video_set_spu(track)

    def _refresh_tracks(self) -> None:
        if self._released or self._restarting:
            return
        # (python-vlc's media.tracks_get() crashes, so the language comes from
        # the track names, "Title - [English]")
        self._audio = _describe(self._mp.audio_get_track_description())
        self._subs = _describe(self._mp.video_get_spu_description())
        if self._restart_tracks is not None and self._audio:
            # Reopened: the same tracks as before (VLC's ids stay the same)
            audio, subtitle = self._restart_tracks
            self._restart_tracks = None
            if audio >= 0:
                self._mp.audio_set_track(audio)
            self._mp.video_set_spu(subtitle)
        self.tracksChanged.emit()

    # ── Events ───────────────────────────────────────────────────────────────

    def _on_event(self, kind: int, value: float) -> None:
        if self._released:
            return
        if self._restarting:
            if kind not in (_PLAYING, _END, _ERROR):
                return  # the old media stopping, the new one opening
            self._finish_reopen(kind)
        status = QMediaPlayer.MediaStatus
        if kind == _OPENING:
            self._set_status(status.LoadingMedia)
        elif kind == _BUFFERING:
            if self._loaded:
                self._set_status(
                    status.BufferedMedia if value >= 100 else status.BufferingMedia
                )
        elif kind == _PLAYING:
            # VLC ignores the volume until its audio output exists
            self._apply_volume()
            if not self._loaded:
                self._loaded = True
                self._hold_until = time.monotonic() + PLAYING_HOLD_S
                self._update_duration()
                self._set_status(status.LoadedMedia)
                self._tracks_timer.start()
            self._set_status(status.BufferedMedia)
            self._set_state(QMediaPlayer.PlaybackState.PlayingState)
        elif kind == _PAUSED:
            self._set_state(QMediaPlayer.PlaybackState.PausedState)
        elif kind == _STOPPED:
            self._set_state(QMediaPlayer.PlaybackState.StoppedState)
        elif kind == _END:
            self._poll.stop()
            self._last_position = self._duration
            self._set_state(QMediaPlayer.PlaybackState.StoppedState)
            self._set_status(status.EndOfMedia)
        elif kind == _ERROR:
            self._poll.stop()
            self._set_status(status.InvalidMedia)
            self._set_state(QMediaPlayer.PlaybackState.StoppedState)
            self.errorOccurred.emit(
                QMediaPlayer.Error.ResourceError, "VLC couldn't play this file"
            )
        elif kind == _LENGTH:
            self._update_duration()
        elif kind == _TRACKS:
            self._tracks_timer.start()

    def _finish_reopen(self, kind: int) -> None:
        self._restarting = False
        if kind != _PLAYING:
            return
        self._tracks_timer.start()
        self._settle_target = self._last_position
        self._settle_deadline = time.monotonic() + REOPEN_SETTLE_S
        if self._restart_seek is not None:
            self._mp.set_time(self._restart_seek)
            self._restart_seek = None
        if self._restart_paused:
            self._mp.set_pause(1)

    def _update_duration(self) -> None:
        length = self._mp.get_length()
        if length and length > 0 and length != self._duration:
            self._duration = length
            self.durationChanged.emit(length)

    def _emit_position(self) -> None:
        if self._state == QMediaPlayer.PlaybackState.PlayingState:
            self.positionChanged.emit(self.position())

    def _set_state(self, state: QMediaPlayer.PlaybackState) -> None:
        if state != self._state:
            self._state = state
            self.playbackStateChanged.emit(state)

    def _set_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status != self._status:
            self._status = status
            self.mediaStatusChanged.emit(status)


_LANG_SUFFIX_RE = re.compile(r"\s*-\s*\[([^\]]*)\]\s*$")
_TRACK_N_RE = re.compile(r"^Track \d+$", re.IGNORECASE)
_languages_by_name: dict[str, QLocale.Language] = {}


def _text(value: bytes | str | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""


def _language(name: str) -> QLocale.Language | None:
    """A language from VLC's name for it ("English") or its code ("eng")."""
    if not _languages_by_name:
        for language in QLocale.Language:
            if language not in (QLocale.Language.AnyLanguage, QLocale.Language.C):
                _languages_by_name[QLocale.languageToString(language).lower()] = (
                    language
                )
    name = name.strip()
    if found := _languages_by_name.get(name.lower()):
        return found
    if found := _languages_by_name.get(name.split(" ")[0].split(",")[0].lower()):
        return found  # "Portuguese (Brazil)", "Spanish; Castilian"
    if len(name) in (2, 3) and name.isalpha():
        kind = (
            QLocale.LanguageCodeType.ISO639Part2
            if len(name) == 3
            else QLocale.LanguageCodeType.ISO639Part1
        )
        language = QLocale.codeToLanguage(name.lower(), kind)
        if language != QLocale.Language.AnyLanguage:
            return language
    return None


def _describe(
    descriptions: list[tuple[int, Any]] | None,
) -> list[tuple[int, QMediaMetaData]]:
    """VLC's track list (minus "Disable") as (VLC id, Qt metadata) pairs."""
    tracks = []
    for track_id, name in descriptions or []:
        if track_id < 0:
            continue
        meta = QMediaMetaData()
        text = _text(name)
        match = _LANG_SUFFIX_RE.search(text)
        title = (text[: match.start()] if match else text).strip()
        if title and not _TRACK_N_RE.match(title):
            meta.insert(QMediaMetaData.Key.Title, title)
        language = _language(match.group(1)) if match else None
        if language is not None:
            meta.insert(QMediaMetaData.Key.Language, language)
        tracks.append((track_id, meta))
    return tracks
