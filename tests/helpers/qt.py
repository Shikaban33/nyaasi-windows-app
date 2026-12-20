"""Qt helpers: one QApplication per run, event pumping, off-screen windows,
uncaught-exception capture, and MANDATORY muted playback.

Windows are real (so VLC gets a native window to draw into) but placed at
(-4000, -4000), off every screen. Set QT_QPA_PLATFORM=offscreen yourself to
run without any native windows (VLC tests then skip their video checks).

Silent playback: every test that plays anything must use muted_players().
- Qt engine: volume 0 and muted before play (mute_qt() for a bare
  QAudioOutput).
- VLC: NOTHING is set on the player. helpers sets NYAATORRENT_NO_AUDIO=1, so
  VLC uses its dummy audio output. Never call set_volume()/audio_set_mute()
  on VLC in tests: VLC applies them to Windows' per-app audio session, which
  Windows remembers for python.exe (the user's real app went silent).
In both, the volume keys and mute toggle become no-ops.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
import traceback
from collections.abc import Callable, Iterator

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

OFFSCREEN = (-4000, -4000)
_app: QApplication | None = None


def qt_app() -> QApplication:
    global _app
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _app = app  # keep a reference
    return app


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_for(cond: Callable[[], bool], timeout: float) -> bool:
    """Process events until `cond()` or `timeout` seconds; returns cond()."""
    app = qt_app()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


def offscreen(widget: QWidget, width: int = 900, height: int = 600) -> QWidget:
    widget.resize(width, height)
    widget.move(*OFFSCREEN)
    return widget


@contextlib.contextmanager
def catch_errors() -> Iterator[list[str]]:
    """Collect uncaught exceptions (Qt slots report them via sys.excepthook)."""
    errors: list[str] = []
    old = sys.excepthook

    def hook(etype, value, tb):
        errors.append("".join(traceback.format_exception(etype, value, tb)))

    sys.excepthook = hook
    try:
        yield errors
    finally:
        sys.excepthook = old


@contextlib.contextmanager
def qt_warnings() -> Iterator[list[str]]:
    """Collect Qt warnings/criticals (FFmpeg chatter is ignored)."""
    messages: list[str] = []

    def handler(mode, _ctx, message):
        if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg):
            if "FFmpeg" not in message and "ffmpeg" not in message:
                messages.append(message)

    old = qInstallMessageHandler(handler)
    try:
        yield messages
    finally:
        qInstallMessageHandler(old)


@contextlib.contextmanager
def auto_answer_dialogs() -> Iterator[list[tuple]]:
    """QMessageBox.question says Yes; warning/information are recorded."""
    seen: list[tuple] = []
    saved = (QMessageBox.question, QMessageBox.warning, QMessageBox.information)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    QMessageBox.warning = staticmethod(lambda *a, **k: seen.append(("warning", a[1:])))
    QMessageBox.information = staticmethod(
        lambda *a, **k: seen.append(("information", a[1:]))
    )
    try:
        yield seen
    finally:
        QMessageBox.question, QMessageBox.warning, QMessageBox.information = saved


def mute_qt(audio) -> None:
    """A QAudioOutput (Qt engine only, never VLC): volume 0 and muted."""
    audio.setVolume(0.0)
    audio.setMuted(True)


def assert_no_audio_env() -> None:
    """VLC tests rely on this (see helpers/__init__.py)."""
    assert os.environ.get("NYAATORRENT_NO_AUDIO") == "1", "NYAATORRENT_NO_AUDIO unset"


@contextlib.contextmanager
def muted_players() -> Iterator[None]:
    """Qt-engine PlayerViews made inside start at volume 0, muted; VLC ones
    are left alone (dummy audio output via NYAATORRENT_NO_AUDIO). Volume keys
    and mute toggle do nothing. MANDATORY for playback tests."""
    from nyaatorrent.streaming import player as player_mod

    cls = player_mod.PlayerView
    orig_init = cls.__init__
    orig_change, orig_toggle = cls._change_volume, cls._toggle_mute

    def init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        if getattr(self, "_vlc", False):
            assert_no_audio_env()  # never touch VLC's volume (see module doc)
        else:
            self.volume_slider.setValue(0)
            mute_qt(self.audio)

    cls.__init__ = init
    cls._change_volume = lambda self, delta: None
    cls._toggle_mute = lambda self: None
    try:
        yield
    finally:
        cls.__init__ = orig_init
        cls._change_volume, cls._toggle_mute = orig_change, orig_toggle
