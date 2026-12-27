"""Playback in a real (off-screen) PlayerView and MainWindow, ALWAYS SILENT
(slow: NYAATORRENT_SLOW=1; needs the test video, see helpers/media.py).

Silence: Qt-engine players get volume 0 + mute; VLC gets nothing set on the
player and plays into its dummy audio output (NYAATORRENT_NO_AUDIO=1, set by
helpers). Never mute VLC: Windows remembers it for python.exe.

Covers: VLC and Qt engines play a batch whose file names have spaces; stop
twice and late events after stop; fullscreen toggles, auto-next, rapid
episode switching and stop while fullscreen/loading; VLC windows moved,
resized and made fullscreen while playing; a slow torrent-like stream (GUI
stays responsive, prebuffer gating, no stream calls after close); the real
MainWindow watching a local batch and closing while playing; MainWindow
streaming from a local seeder on libtorrent and on the Go engine sidecar
(the torrent-engine package's exe, skipped when missing), whose process is
gone once the window closed; MainWindow falling back to libtorrent when the
sidecar exe isn't there; on the Go engine, an MP4 with its index at the END
starts and seeks in both players although only the file's start is preloaded
(head only: the end is fetched when the player reads it).

Guards: VLC URL with spaces needing FullyEncoded (VLC refused the MRL), the
VLC log-callback deadlock (Qt moving VLC's window while a VLC thread waited
for the GIL froze the app - a hang here is killed by faulthandler after
PLAYBACK_TIMEOUT), the deleted-widget overlay crash (main window events after
the player is deleted), stream calls on a closed torrent handle.
"""

import faulthandler
import json
import os
import threading
import time
import unittest

import helpers
from helpers.media import end_index_folder, episode_folder, require_video
from helpers.qt import (
    auto_answer_dialogs,
    catch_errors,
    muted_players,
    offscreen,
    pump,
    qt_app,
    wait_for,
)
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from nyaatorrent.gui.settings import DEFAULT_SETTINGS, PLAYER_QT, PLAYER_VLC
from nyaatorrent.streaming import vlc_backend
from nyaatorrent.streaming.local import LocalSource
from nyaatorrent.streaming.player import PlayerView
from nyaatorrent.streaming.server import StreamServer

PLAYBACK_TIMEOUT = 600  # seconds for the whole module: a deadlock dies here
OFFSCREEN_QPA = os.environ.get("QT_QPA_PLATFORM") == "offscreen"


def setUpModule():
    if not helpers.SLOW:
        raise unittest.SkipTest("slow integration test: set NYAATORRENT_SLOW=1")
    require_video()
    qt_app()
    faulthandler.dump_traceback_later(PLAYBACK_TIMEOUT, exit=True)


def tearDownModule():
    faulthandler.cancel_dump_traceback_later()


class PlayerCase(unittest.TestCase):
    engine = PLAYER_QT

    def setUp(self):
        if self.engine == PLAYER_VLC:
            if not vlc_backend.vlc_available():
                self.skipTest("libVLC not available")
            if OFFSCREEN_QPA:
                self.skipTest("VLC needs a native window (QT_QPA_PLATFORM=offscreen)")
        self.folder = episode_folder(3)
        self.server = StreamServer()
        self.addCleanup(self.server.shutdown)
        self.settings = dict(DEFAULT_SETTINGS, video_player=self.engine)
        self.settings["auto_play_next"] = True
        self.win = offscreen(QWidget())
        self.win.show()
        self.addCleanup(self._close_win)
        mute = muted_players()
        mute.__enter__()
        self.addCleanup(mute.__exit__, None, None, None)
        self.errors = self.enterContext(catch_errors())

    def _close_win(self):
        self.win.close()
        self.win.deleteLater()
        pump(0.2)

    def make_view(self, source=None, **kwargs):
        v = PlayerView(
            source or LocalSource(self.folder),
            self.server,
            "Test",
            settings=self.settings,
            parent=self.win,
            **kwargs,
        )
        v.resize(900, 600)
        self.assertMuted(v)
        v.show()
        return v

    def assertMuted(self, v):  # noqa: N802
        """Qt: volume 0 and muted. VLC: dummy audio output only (volume and
        mute would stick to Windows' per-app session for python.exe)."""
        if v._vlc:
            self.assertEqual(os.environ.get("NYAATORRENT_NO_AUDIO"), "1")
        else:
            self.assertEqual(v.volume_slider.value(), 0)
            self.assertTrue(v.audio.isMuted())

    def playing(self, v):
        return lambda: v.player.position() > 0

    def tearDown(self):
        self.assertEqual(self.errors, [], "\n".join(self.errors))


class BasicPlayback:
    def test_plays_muted_then_stops_twice(self):
        v = self.make_view()
        self.assertTrue(wait_for(self.playing(v), 20), v.status_label.text())
        self.assertMuted(v)
        v._seek_by(3000)
        pump(1)
        self.assertMuted(v)
        v._change_volume(50)  # the Up key: must not unmute in tests
        self.assertMuted(v)
        self.assertTrue(v.stop())
        self.assertTrue(v.stop())
        v.deleteLater()
        pump(1.0)  # late events and timers after stop


class QtPlayback(BasicPlayback, PlayerCase):
    engine = PLAYER_QT


class VlcPlayback(BasicPlayback, PlayerCase):
    engine = PLAYER_VLC

    def test_window_moves_resizes_fullscreen_while_playing(self):
        """The log-callback deadlock: Qt touching VLC's window."""
        v = self.make_view()
        self.assertTrue(wait_for(self.playing(v), 20), v.status_label.text())
        for i in range(8):
            self.win.move(-4000 - i * 10, -4000)
            self.win.resize(800 + i * 20, 500 + i * 10)
            v._toggle_fullscreen()
            pump(0.15)
        v._set_fullscreen(False)
        pump(0.3)
        pos = v.player.position()
        self.assertTrue(wait_for(lambda: v.player.position() > pos, 10), "frozen")
        v.stop()
        v.deleteLater()

    def test_rapid_reopen_and_switch(self):
        v = self.make_view()
        self.assertTrue(wait_for(self.playing(v), 20))
        for i in (2, 0, 1, 2, 0, 1):
            v.play_episode(v.episode_box.itemData(i).path)
            v._seek_by(3000)
            pump(0.1)
        self.assertTrue(wait_for(self.playing(v), 20))
        self.assertMuted(v)
        v.stop()
        v.deleteLater()
        pump(0.5)


class Lifecycle(PlayerCase):
    """Stress, Qt engine (from the lifecycle harness)."""

    engine = PLAYER_QT

    def test_fullscreen_autonext_switching_stop(self):
        progress = []
        v = self.make_view(on_progress=lambda *a: progress.append(a))
        self.assertTrue(wait_for(self.playing(v), 20), v.status_label.text())
        for _ in range(6):
            v._toggle_fullscreen()
            pump(0.1)
        self.assertFalse(v._fullscreen)
        v._seek_by(10_000)
        v.player.setPosition(max(0, v.player.duration() - 1500))
        self.assertTrue(
            wait_for(lambda: v.episode_box.currentIndex() == 1, 15), "no auto-next"
        )
        wait_for(self.playing(v), 10)
        for i in (2, 0, 1, 2, 0, 2):
            v.play_episode(v.episode_box.itemData(i).path)
            v._seek_by(3000)
            v.position_slider.setValue(5000)
            v.position_slider.sliderReleased.emit()
            pump(0.05)
        self.assertTrue(wait_for(self.playing(v), 15))
        self.assertEqual(v.episode_box.currentIndex(), 2)
        v._set_fullscreen(True)
        pump(0.2)
        v.play_episode(v.episode_box.itemData(1).path)
        self.assertTrue(v.stop())  # while fullscreen and loading
        v.deleteLater()
        pump(0.3)
        # The window keeps living and getting events after the player is gone
        self.win.resize(800, 500)
        self.win.move(-4100, -4000)
        self.win.showMinimized()
        pump(0.3)
        self.win.showNormal()
        pump(3.5)  # past the reconnect/recovery timers
        for n in range(3):  # stopped right after starting
            v = self.make_view()
            pump(0.15 * n)
            v.stop()
            v.deleteLater()
            pump(0.05)
        pump(0.5)


class SlowStream(LocalSource):
    """A torrent-like source whose status calls take 0.3 s each."""

    is_local = False
    shared = False
    info_hash = "abc"
    SLOW = 0.3

    def __init__(self, path):
        super().__init__(path)
        self.problem = ""
        self.calls_after_close = 0
        self.gui_calls = 0
        self.ready_at = time.monotonic() + 2.0
        self.prefetched = []

    def _slow(self):
        if self.closed:
            self.calls_after_close += 1
            raise RuntimeError("invalid torrent handle used")
        if threading.current_thread() is threading.main_thread():
            self.gui_calls += 1
        time.sleep(self.SLOW)

    def has_metadata(self):
        self._slow()
        return True

    def stats(self):
        self._slow()
        return {"speed_mb": 1.5, "peers": 7, "seeds": 2, "downloaded_pct": 42.0}

    def prebuffer_status(self):
        self._slow()
        ready = time.monotonic() > self.ready_at
        return (8 if ready else 3) * helpers.MB, 8 * helpers.MB, ready

    def check_health(self):
        self._slow()
        return self.problem

    def prefetch(self, video):
        self.prefetched.append(video.index)

    def set_duration(self, ms):
        pass


class SlowStreamPlayback(PlayerCase):
    engine = PLAYER_QT

    def test_gui_responsive_gated_and_no_calls_after_close(self):
        stream = SlowStream(self.folder)
        stream.ready_at = time.monotonic() + 1e9  # until we say so
        v = self.make_view(source=stream)
        gaps, last = [], [time.monotonic()]

        def tick():
            now = time.monotonic()
            gaps.append(now - last[0])
            last[0] = now

        probe = QTimer()
        probe.timeout.connect(tick)
        probe.start(20)
        pump(2.5)
        self.assertEqual(v.player.position(), 0, "played before the prebuffer")
        stream.ready_at = time.monotonic()
        self.assertTrue(wait_for(self.playing(v), 20), v.status_label.text())
        self.assertIn("peers", v.status_label.text())
        stream.problem = "no peers are sending data"
        v.player.setPosition(max(0, v.player.duration() - 150_000))
        pump(2)
        probe.stop()
        self.assertLess(max(gaps[5:]), 1.0, "GUI blocked by stream status calls")
        v.stop()
        v.deleteLater()
        pump(1.5)
        self.assertEqual(stream.calls_after_close, 0)


class MainWindowLocal(unittest.TestCase):
    """The real MainWindow (lite mode, Qt engine) watching a local batch."""

    def setUp(self):
        helpers.check_isolated()
        from nyaatorrent.gui import settings

        settings.SETTINGS_FILE.write_text(
            json.dumps(
                {"lite_mode": True, "video_player": PLAYER_QT, "auto_play_next": True}
            )
        )
        self.folder = episode_folder(3)
        self.enterContext(muted_players())
        self.dialogs = self.enterContext(auto_answer_dialogs())
        self.errors = self.enterContext(catch_errors())

    def test_watch_switch_stop_rewatch_close(self):
        from nyaatorrent.gui.main_window import PLAYER_PAGE, MainWindow

        w = offscreen(MainWindow(), 1100, 700)
        w.show()
        pump(0.5)

        def playing():
            return w._player is not None and w._player.player.position() > 0

        w._watch_local(str(self.folder), "key-batch")
        self.assertTrue(wait_for(playing, 20))
        self.assertTrue(w._player.audio.isMuted())
        self.assertEqual(w.stacked.currentIndex(), PLAYER_PAGE)
        w._player._set_fullscreen(True)
        pump(0.4)
        self.assertTrue(w.sidebar.isHidden())
        w._player._play_next()
        pump(0.3)
        w._player._on_stop_clicked()  # stop while fullscreen and loading
        pump(0.5)
        self.assertIsNone(w._player)
        self.assertFalse(w.isFullScreen())
        self.assertTrue(w.sidebar.isVisible())
        for i in range(4):  # watch and stop at once, repeatedly
            w._watch_local(str(self.folder), "key-batch")
            pump(0.1 * i)
            w._player._on_stop_clicked()
            pump(0.02)
        w._watch_local(str(self.folder), "key-batch")
        self.assertTrue(wait_for(playing, 20))
        first = w._player
        single = next(self.folder.iterdir())
        w._watch_local(str(single), "key-single")  # replace (dialog says Yes)
        self.assertIsNot(first, w._player)
        self.assertTrue(wait_for(playing, 20))
        w._player._set_fullscreen(True)
        pump(0.3)
        t = time.monotonic()
        w.close()
        self.assertLess(time.monotonic() - t, 10)
        self.assertIsNone(w._player)
        pump(1.0)
        w.deleteLater()
        pump(0.5)
        self.assertEqual(self.errors, [], "\n".join(self.errors))
        self.assertIsNotNone(w.library.last_watched("key-batch"))


class MainWindowTorrent(unittest.TestCase):
    """MainWindow._watch streaming from a throttled local seeder (Qt engine):
    seek and switch while buffering, Stop while buffering in fullscreen,
    watch the same torrent again at once, close while playing. On libtorrent
    here (the engine is taken away); see MainWindowGoEngine."""

    go = False

    def setUp(self):
        from helpers.seeder import OFFLINE_SETTINGS, LocalSeeder, make_offline

        from nyaatorrent.gui import settings

        helpers.check_isolated()
        make_offline()
        settings.SETTINGS_FILE.write_text(
            json.dumps(
                {
                    "lite_mode": True,
                    "video_player": PLAYER_QT,
                    "buffer_size": "2 MB",
                    "prewarm_torrents": False,
                    "auto_play_next": False,
                }
            )
        )
        self.seeder = LocalSeeder(
            name="TShow", source=episode_folder(3), rate=1500 * 1024, piece=64 * 1024
        )
        self.addCleanup(self.seeder.close)
        self.magnet = self.seeder.magnet
        if self.go:
            from helpers.seeder import LocalTracker

            from nyaatorrent.streaming.go_engine import engine_exe

            if engine_exe() is None:
                self.skipTest("the torrent-engine package's exe is missing")
            # Through a tracker as well (the engine also takes the magnet's x.pe)
            tracker = LocalTracker([("127.0.0.1", self.seeder.port)])
            self.addCleanup(tracker.close)
            self.magnet = tracker.magnet_for(self.seeder)
        self.offline = OFFLINE_SETTINGS
        self.enterContext(muted_players())
        self.dialogs = self.enterContext(auto_answer_dialogs())
        self.errors = self.enterContext(catch_errors())

    def test_watch_from_local_seeder(self):
        from nyaatorrent.backend.models import SearchResult
        from nyaatorrent.gui.main_window import MainWindow
        from nyaatorrent.streaming.go_engine import EngineProcess, GoStreamSession
        from nyaatorrent.streaming.player import STREAM_CACHE_DIR

        w = offscreen(MainWindow(), 1100, 700)
        w.torrent_service.session.apply_settings(self.offline)
        w.warmer.take = lambda magnet: None
        if self.go:
            # Bound to 127.0.0.1: nothing leaves the machine
            bind = ["-bind", "127.0.0.1"]
            w.engine = EngineProcess(STREAM_CACHE_DIR, extra_args=bind)
        else:
            w.engine = None
        w.show()
        r = SearchResult(
            name="TShow", category="c", size="50 MiB", seeders=1, leechers=0,
            date="d", magnet=self.magnet, download_url="u", url="u",
        )  # fmt: skip

        def playing():
            return w._player is not None and w._player.player.position() > 0

        names = sorted(p.name for p in (self.seeder.root / "TShow").iterdir())
        w._watch(r)
        self.assertEqual(isinstance(w._player.stream, GoStreamSession), self.go)
        pump(1.0)
        w._player._seek_by(10_000)
        w._player.play_episode(f"TShow/{names[1]}")
        pump(0.3)
        w._player.play_episode(f"TShow/{names[2]}")
        self.assertTrue(wait_for(playing, 60), w._player.status_label.text())
        self.assertTrue(w._player.audio.isMuted())
        w._player._set_fullscreen(True)
        pump(0.3)
        w._player.play_episode(f"TShow/{names[0]}")
        pump(0.5)
        w._player._on_stop_clicked()  # while buffering, in fullscreen
        pump(0.2)
        t = time.monotonic()
        w._watch(r)  # the same torrent again at once
        self.assertLess(time.monotonic() - t, 8, "re-watch blocked the GUI")
        self.assertTrue(wait_for(playing, 60), w._player.status_label.text())
        sidecar = w.engine._proc if self.go else None
        if self.go:
            self.assertIsNone(sidecar.poll(), "the engine isn't running")
        t = time.monotonic()
        w.close()
        self.assertLess(time.monotonic() - t, 10)
        if self.go:  # the sidecar never outlives the window
            self.assertIsNotNone(sidecar.poll(), "the engine is still running")
            self.assertFalse(w.engine.running())
        pump(1)
        w.deleteLater()
        pump(0.3)
        self.assertEqual(self.dialogs, [])
        self.assertEqual(self.errors, [], "\n".join(self.errors))


class MainWindowGoEngine(MainWindowTorrent):
    """The same on the Go engine sidecar (the real exe)."""

    go = True


class EndIndexGoEngine(unittest.TestCase):
    """The Go engine preloads only the start of a file (head only). An MP4
    whose index (moov) is at the end must still start and seek: the engine
    fetches the end when the player reads it."""

    def setUp(self):
        from helpers.seeder import make_offline

        from nyaatorrent.streaming.go_engine import engine_exe

        if engine_exe() is None:
            self.skipTest("the torrent-engine package's exe is missing")
        helpers.check_isolated()
        make_offline()
        self.enterContext(muted_players())
        self.dialogs = self.enterContext(auto_answer_dialogs())
        self.errors = self.enterContext(catch_errors())

    def watch(self, engine, name):
        from helpers.seeder import LocalSeeder, LocalTracker

        from nyaatorrent.backend.models import SearchResult
        from nyaatorrent.gui import settings
        from nyaatorrent.gui.main_window import MainWindow
        from nyaatorrent.streaming.go_engine import EngineProcess, GoStreamSession
        from nyaatorrent.streaming.player import STREAM_CACHE_DIR

        if engine == PLAYER_VLC and (OFFSCREEN_QPA or not vlc_backend.vlc_available()):
            self.skipTest("VLC needs libVLC and a native window")
        settings.SETTINGS_FILE.write_text(
            json.dumps(
                {
                    "lite_mode": True,
                    "video_player": engine,
                    "buffer_size": "2 MB",
                    "prewarm_torrents": False,
                    "auto_play_next": False,
                }
            )
        )
        seeder = LocalSeeder(
            name=name, source=end_index_folder(2), rate=1500 * 1024, piece=64 * 1024
        )
        self.addCleanup(seeder.close)
        tracker = LocalTracker([("127.0.0.1", seeder.port)])
        self.addCleanup(tracker.close)
        w = offscreen(MainWindow(), 1100, 700)
        w.warmer.take = lambda magnet: None
        w.engine = EngineProcess(STREAM_CACHE_DIR, extra_args=["-bind", "127.0.0.1"])
        w.show()
        r = SearchResult(
            name=name, category="c", size="33 MiB", seeders=1, leechers=0,
            date="d", magnet=tracker.magnet_for(seeder), download_url="u", url="u",
        )  # fmt: skip
        w._watch(r)
        player = w._player
        self.assertIsInstance(player.stream, GoStreamSession)
        status = player.status_label.text
        self.assertTrue(wait_for(lambda: player.player.position() > 0, 60), status())
        # The buffering bar's total is the buffer size alone (no 4 MB tail)
        self.assertEqual(player.stream.prebuffer_status()[1], 2 * 1024 * 1024)
        duration = player.player.duration()
        self.assertGreater(duration, 0)
        target = duration * 6 // 10
        player.player.setPosition(target)
        self.assertTrue(
            wait_for(lambda: player.player.position() > target + 500, 60), status()
        )
        w.close()
        pump(1)
        w.deleteLater()
        pump(0.3)
        self.assertEqual(self.dialogs, [])
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_qt_starts_and_seeks(self):
        self.watch(PLAYER_QT, "EndQt")

    def test_vlc_starts_and_seeks(self):
        self.watch(PLAYER_VLC, "EndVlc")


class MainWindowEngineChoice(unittest.TestCase):
    """Which engine MainWindow streams with: libtorrent when the sidecar exe
    isn't there (or is turned off), and nothing is started for it."""

    def setUp(self):
        from nyaatorrent.gui import settings

        helpers.check_isolated()
        settings.SETTINGS_FILE.write_text(
            json.dumps({"lite_mode": True, "video_player": PLAYER_QT})
        )
        self.errors = self.enterContext(catch_errors())

    def test_libtorrent_when_the_engine_is_missing(self):
        from unittest import mock

        from nyaatorrent.gui.main_window import MainWindow
        from nyaatorrent.streaming import go_engine
        from nyaatorrent.streaming.warmup import GoWarmer, TorrentWarmer

        with mock.patch.dict(os.environ, {go_engine.ENGINE_CHOICE_ENV: "libtorrent"}):
            self.assertIsNone(go_engine.engine_exe())
            w = offscreen(MainWindow(), 1100, 700)
        self.assertIsNone(w.engine)
        self.assertIsInstance(w.warmer, TorrentWarmer)
        w.close()
        pump(0.3)
        w.deleteLater()
        pump(0.3)
        if go_engine.engine_exe() is not None:
            # With the exe: the Go engine, not started until something streams
            w = offscreen(MainWindow(), 1100, 700)
            self.assertIsNotNone(w.engine)
            self.assertIsInstance(w.warmer, GoWarmer)
            self.assertFalse(w.engine.running())
            w.close()
            self.assertFalse(w.engine.running())
            pump(0.3)
            w.deleteLater()
            pump(0.3)
        self.assertEqual(self.errors, [], "\n".join(self.errors))


if __name__ == "__main__":
    unittest.main()
