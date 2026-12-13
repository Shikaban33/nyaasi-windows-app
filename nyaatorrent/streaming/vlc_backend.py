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
import os
import re
import sys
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
REOPEN_SETTLE_S = 5.0  # longest the reopened media may take to reach its start
_vlc: Any = None  # the python-vlc module, once loaded
_load_error: str | None = None

# libVLC's error messages (their printf formats) that the player reacts to.
# The d3d11va decoder runs out of surfaces (HEVC and H.264 alike: VLC 3 gets a
# too small surface pool from a video window it doesn't own): frames are lost
# until the media is reopened with software decoding.
_HW_FAILED = b"hardware acceleration picture allocation failed"
# No audio device could be opened for this media (device busy, unplugged or
# switching): the video plays silently unless the media is reopened.
_AUDIO_FAILED = b"failed to create audio output"
# Harmless errors not worth printing: Windows refusing the taskbar thumbnail
# clip of the video window when it closes; the prefetch filter noting a read
# while paused (it simply resumes reading).
_QUIET_ERRORS = (b"SetThumbNailClip failed", b"reading while paused")
_LOG_REPEATS = 3  # the same error printed at most this often per player
_LOG_ERROR = 4  # libvlc_log_level LIBVLC_ERROR
_SAFE_FORMAT_RE = re.compile(
    rb"%(?:%|[-+ #0]*\d*(?:\.\d+)?(?:ll|l|h|I64)?[diouxXcspfgeE])"
)
# Software decoding unless NYAATORRENT_VLC_HW=1: VLC's D3D11VA decoding loses
# frames on some GPUs (see _HW_FAILED), and any recent CPU decodes 1080p H.264
# and HEVC easily. With hardware decoding on, a failure switches to software
# for the rest of the session.
_software_decoding = os.environ.get("NYAATORRENT_VLC_HW") != "1"
_live_players: weakref.WeakSet[VlcMediaPlayer] = weakref.WeakSet()
_vsnprintf: Any = None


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


def _format_log(fmt: bytes, args: Any) -> str:
    """A libVLC log message as text. The C runtime's printf only knows the
    plain conversions: a format with others (%zu, %*s...) is shown unformatted
    rather than risk reading its arguments wrong."""
    global _vsnprintf
    if b"%" in _SAFE_FORMAT_RE.sub(b"", fmt):
        return fmt.decode("utf-8", "replace")
    if _vsnprintf is None:
        _vsnprintf = ctypes.cdll.msvcrt._vsnprintf
        _vsnprintf.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_void_p,
        ]
    buffer = ctypes.create_string_buffer(1024)
    _vsnprintf(buffer, len(buffer) - 1, fmt, args)
    return buffer.value.decode("utf-8", "replace")


@atexit.register
def _stop_logging() -> None:
    # A player never released still has VLC threads that log: they must not
    # call into Python while the interpreter shuts down
    for player in list(_live_players):
        player._unset_log()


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
        self.custom_subtitles = True
        self._ignore_next_release = False

    def paintEvent(self, _event: QPaintEvent) -> None:
        # Black until (and between) VLC's frames; VLC draws in its own child
        # window on top. Opaque, so without this the page behind showed through.
        QPainter(self).fillRect(self.rect(), QColor("black"))

    def set_custom_subtitles(self, enabled: bool) -> None:
        self.custom_subtitles = enabled  # applies from the next player opened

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
    _log_event = Signal(bytes)  # one of the errors above, from VLC's threads

    def __init__(self, parent: QObject, options: list[str]) -> None:
        super().__init__(parent)
        vlc = vlc_module()
        # --quiet: no console logger (and FFmpeg's own stderr output off);
        # VLC's messages go to _on_log instead
        self._instance = vlc.Instance(["--quiet", "--no-video-title-show", *options])
        self._log_cb = self._make_log_callback()
        self._instance.log_set(self._log_cb, None)
        _live_players.add(self)
        self._mp = self._instance.media_player_new()
        self._mp.video_set_mouse_input(False)
        self._mp.video_set_key_input(False)
        self._source = QUrl()
        self._state = QMediaPlayer.PlaybackState.StoppedState
        self._status = QMediaPlayer.MediaStatus.NoMedia
        self._duration = 0
        self._last_position = 0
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
        self._audio_retried = False  # for this source
        self._source_id = 0  # bumped per setSource; stale retries check it
        self._event.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        self._log_event.connect(self._on_log, Qt.ConnectionType.QueuedConnection)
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
        self._poll = QTimer(self)
        self._poll.setInterval(POSITION_POLL_MS)
        self._poll.timeout.connect(self._emit_position)
        # Tracks arrive one by one: report them once they've settled
        self._tracks_timer = QTimer(self)
        self._tracks_timer.setSingleShot(True)
        self._tracks_timer.setInterval(300)
        self._tracks_timer.timeout.connect(self._refresh_tracks)

    def _forward(self, event: Any, kind: int) -> None:  # on a VLC thread
        value = 0.0
        if kind == _BUFFERING:
            value = float(event.u.new_cache)
        self._event.emit(kind, value)

    # ── VLC's log ────────────────────────────────────────────────────────────

    def _make_log_callback(self) -> Any:
        player = weakref.ref(self)  # the callback mustn't keep the player alive
        printed: dict[bytes, int] = {}  # format -> times printed

        @vlc_module().CallbackDecorators.LogCb
        def on_log(_data: Any, level: int, _ctx: Any, fmt: bytes, args: Any) -> None:
            # On VLC's threads, for every message: errors only, and quickly
            if level < _LOG_ERROR or not fmt:
                return
            try:
                if fmt.startswith((_HW_FAILED, _AUDIO_FAILED)):
                    if (target := player()) is not None:
                        target._log_event.emit(fmt)
                elif not fmt.startswith(_QUIET_ERRORS):
                    count = printed[fmt] = printed.get(fmt, 0) + 1
                    if count <= _LOG_REPEATS:
                        print(f"[vlc] {_format_log(fmt, args)}", file=sys.stderr)
            except Exception:  # noqa: BLE001 (nothing may escape into libVLC)
                pass

        return on_log

    def _unset_log(self) -> None:
        # Waits for callbacks in progress: none run after this
        if self._log_cb is not None:
            self._instance.log_unset()
            self._log_cb = None

    def _on_log(self, fmt: bytes) -> None:
        if self._released or self._source.isEmpty():
            return
        if fmt.startswith(_HW_FAILED) and not self._software:
            print(
                "[vlc] hardware decoding failed: continuing in software",
                file=sys.stderr,
            )
            self._use_software_decoding()
            self._reopen()
        elif fmt.startswith(_AUDIO_FAILED) and not self._audio_retried:
            # Often brief (the device was busy or switching): try once more
            self._audio_retried = True
            source_id = self._source_id
            QTimer.singleShot(
                AUDIO_RETRY_DELAY_MS, lambda: self._retry_audio(source_id)
            )

    def _use_software_decoding(self) -> None:
        global _software_decoding
        self._software = _software_decoding = True  # later episodes too

    def _retry_audio(self, source_id: int) -> None:
        playing = (
            QMediaPlayer.PlaybackState.PlayingState,
            QMediaPlayer.PlaybackState.PausedState,
        )
        if source_id == self._source_id and self._state in playing:
            self._reopen()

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
        self._source = QUrl(url)
        self._source_id += 1
        self._loaded = False
        self._restarting = False
        self._restart_tracks = None
        self._restart_seek = None
        self._settle_target = None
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
        if not self._released and not self._source.isEmpty():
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
            self._mp.audio_set_volume(self._volume)
            if not self._loaded:
                self._loaded = True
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
