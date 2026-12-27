"""Streaming on the Go torrent engine sidecar (streaming.go_engine, GoWarmer).

Fast tests run a fake engine (helpers/fake_engine.py: the wire protocol of
torrent-engine's PROTOCOL.md, serving files from a local folder) as a real
subprocess, or a stub. The slow tests at the end run the real
exe of the torrent-engine package (skipped when it isn't installed) against a
LocalSeeder found through a LocalTracker, bound to 127.0.0.1.

Guards: finding the exe (the torrent-engine package's, env override,
opt-out, None without the package or its exe); a lazy start, the
handshake, a restart after the engine died (its handles are gone: streams
open again and set up their file again) and shutdown, also when the app's
stdin pipe closes; GoStreamSession as a drop-in for StreamSession (video
list order and filter, the urgent preload with head and resume point but no
tail (head only, like TorrServer: the buffering bar totals the buffer size,
not also the file's last 4 MB), prebuffer status, a background prefetch
once per file, the read-ahead from the duration, reads through Range
requests, stats keys, cache entry, close deleting the data); opening never
blocks on Nyaa's .torrent: it opens with the magnet at once and hands the
.torrent over by a second open whose extra handle is closed again (not after
close()); stream URLs carry ?client= (the built-in player "player", "Open
in VLC/mpv" "external", so they don't end each other's streams); open errors
are reported; check_health's wording and rate-limited reannounce; the
warmer opening and preloading on the engine, handing its handle over
instead of opening twice, its limits, idle drop and take-while-opening; a
close while the open is still on its way leaves no handle behind; GUI-thread
calls (close, stream_url, stats, select,
prebuffer_status) never wait for an engine request held under the session's
lock or for an engine start (after a crash the torrent is opened again in the
background), and a close during the .torrent hand-over still deletes the data;
EngineProcess.ensure(wait=False) doesn't wait for a start in progress; an
open is retried while the engine restarts, and open_error is set only once
the retries ran out; each reading thread reads as a ?client= of its own (two
concurrent reads used to end each other); a warm torrent dropped by the
warmer stays in cache_entries() until its engine close is done (a prune in
between could delete data the engine still had open); the real exe honours
a magnet's x.pe peers (no tracker) and installs the .torrent of a second
open on a torrent without peers; while the engine restarts the player shows
"Waiting for the torrent engine..." and asks for the URL again, and that retry
ends with stop() and with the widget's deletion (a timer firing into a deleted
PlayerView); the real exe's file_bytes_completed (hash-checked pieces only)
still reaches the file's size once the whole episode is here, which
"Episode fully downloaded" and check_health's "nothing left to get stuck on"
rely on; select() on a session whose engine restarted doesn't cancel its old
preload ids on the NEW engine process (ids start at 1 again there, so the id
may be someone else's preload), and the warmer doesn't prime a warm handle of
an older engine process; a stream closed while its open (or the .torrent
hand-over) is on its way stays in the engine's closing_cache_entries(), which
MainWindow's cache trimming keeps, until that late close is done, and then a
prune runs; select(), set_duration() and prebuffer_status() make no engine
request on the calling (GUI) thread, and PlayerView switches episodes without
waiting for the status thread's lock or engine requests; an upper-case hex
magnet is the same torrent and cache entry (release-picker's info_hash_of),
and a link that is no magnet is refused without an engine request.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import helpers
from helpers.seeder import wait_until
from helpers.torrents import make_torrent

from nyaatorrent.streaming import go_engine, warmup
from nyaatorrent.streaming.engine import READ_AHEAD, StreamClosedError
from nyaatorrent.streaming.episodes import save_metadata
from nyaatorrent.streaming.go_engine import (
    EngineProcess,
    EngineUnavailableError,
    GoStreamSession,
    WarmHandle,
)
from nyaatorrent.streaming.warmup import GoWarmer

FAKE_ENGINE = Path(helpers.__file__).resolve().parent / "fake_engine.py"
MB = helpers.MB
NAMES = ["Show - 02.mkv", "Show - 01.mkv", "notes.txt", "Show - 10.mkv"]


def fake_engine(cache: Path, source: Path) -> EngineProcess:
    """An EngineProcess running the fake engine, serving files from `source`."""
    os.environ["FAKE_ENGINE_SOURCE"] = str(source)  # (inherited by the child)
    return EngineProcess(
        cache,
        state_dir=cache.parent / "state",
        command=[sys.executable, str(FAKE_ENGINE)],
    )


def engine_log(engine: EngineProcess) -> list:
    return engine.request("GET", "/log")["log"]


def calls(engine: EngineProcess, method: str, prefix: str) -> list:
    return [e for e in engine_log(engine) if e[0] == method and e[1].startswith(prefix)]


def kill(engine: EngineProcess) -> None:
    engine._proc.kill()
    engine._proc.wait(5)


class FakeEngineCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        self.cache = self.dir / "streams"
        self.cache.mkdir()
        self.info, self.torrent = make_torrent(self.dir / "src", NAMES)
        self.key = str(self.info.info_hashes().v1)
        self.magnet = f"magnet:?xt=urn:btih:{self.key}&dn=Show"
        self.engine = fake_engine(self.cache, self.dir / "src")
        self.addCleanup(self.engine.shutdown)
        restart = go_engine.RESTART_EVERY
        go_engine.RESTART_EVERY = 0
        self.addCleanup(setattr, go_engine, "RESTART_EVERY", restart)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def source(self, path: str) -> bytes:
        return (self.dir / "src" / path).read_bytes()

    def session(self, **kwargs) -> GoStreamSession:
        s = GoStreamSession(
            self.engine, self.magnet, self.cache, prebuffer=MB, **kwargs
        )
        self.addCleanup(s.close)
        self.assertTrue(wait_until(s.has_metadata, 10), s.open_error)
        return s


class Discovery(unittest.TestCase):
    def test_env_override_and_opt_out(self):
        folder = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        exe = folder / "engine.exe"
        exe.write_bytes(b"")
        with mock.patch.dict(os.environ, {go_engine.ENGINE_EXE_ENV: str(exe)}):
            self.assertEqual(go_engine.engine_exe(), exe)
            os.environ[go_engine.ENGINE_CHOICE_ENV] = "libtorrent"
            self.assertIsNone(go_engine.engine_exe())
        missing = folder / "nope.exe"  # a missing override doesn't fall back
        with mock.patch.dict(os.environ, {go_engine.ENGINE_EXE_ENV: str(missing)}):
            self.assertIsNone(go_engine.engine_exe())

    def test_the_torrent_engine_package_exe(self):
        exe = Path(tempfile.mkdtemp(dir=helpers.TEMP)) / "torrentengine.exe"
        exe.write_bytes(b"")

        def no_exe():
            raise FileNotFoundError("no exe")

        # (sys.modules entry, expected): None makes `import torrent_engine` fail
        cases = [
            (types.SimpleNamespace(exe_path=lambda: exe), exe),
            (None, None),  # no package: libtorrent
            (types.SimpleNamespace(exe_path=no_exe), None),
        ]
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in (go_engine.ENGINE_EXE_ENV, go_engine.ENGINE_CHOICE_ENV)
        }
        for package, expected in cases:
            with (
                self.subTest(expected=expected, package=package),
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.dict(sys.modules, {"torrent_engine": package}),
            ):
                self.assertEqual(go_engine.engine_exe(), expected)


class Process(FakeEngineCase):
    def test_lazy_start_restart_and_shutdown(self):
        self.assertFalse(self.engine.running())  # nothing until first use
        self.assertTrue(self.engine.request("GET", "/status")["running"])
        self.assertEqual(self.engine.generation, 1)
        port = self.engine._port
        kill(self.engine)
        with self.assertRaises(EngineUnavailableError):
            self.engine.request("GET", "/status", start=False)
        self.engine.request("GET", "/status")  # started again
        self.assertEqual(self.engine.generation, 2)
        self.assertNotEqual(self.engine._port, port)
        proc = self.engine._proc
        self.engine.shutdown()
        self.assertIsNotNone(proc.poll())
        with self.assertRaises(EngineUnavailableError):
            self.engine.request("GET", "/status")

    def test_exits_when_the_app_is_gone(self):
        self.engine.ensure()
        proc = self.engine._proc
        proc.stdin.close()  # what the OS does when the app dies
        self.assertEqual(proc.wait(10), 0)

    def test_missing_exe(self):
        engine = EngineProcess(self.cache, exe=self.dir / "missing.exe")
        with self.assertRaises(EngineUnavailableError):
            engine.ensure()
        s = GoStreamSession(engine, self.magnet, self.cache)
        self.assertTrue(s._opened.wait(5))
        self.assertIn("didn't start", s.open_error)
        self.assertFalse(s.has_metadata())


class Session(FakeEngineCase):
    def setUp(self):
        super().setUp()
        save_metadata(self.cache, self.info)  # the engine reads -meta too

    def test_drop_in_for_stream_session(self):
        s = self.session()
        self.assertEqual(s.name(), "Show")
        self.assertFalse(s.shared)
        videos = s.video_files()
        self.assertEqual(
            [v.name for v in videos],
            ["Show - 01.mkv", "Show - 02.mkv", "Show - 10.mkv"],
        )
        self.assertEqual(s.cache_entry(), f"{self.key}.go")
        self.assertTrue((self.cache / f"{self.key}.go").is_dir())

        first = videos[0]
        s.select(first, 0.5)
        self.assertTrue(s.wait_idle())  # (its requests go out in the background)
        (preload,) = calls(self.engine, "POST", "/t/1/preload")
        start = int(first.size * 0.5) - MB // 2
        self.assertEqual(
            preload[2],
            {
                "file": first.index,
                "head": MB,
                "tail": 0,  # head only: the engine fetches the end when read
                "resume_at": max(0, start),
                "resume_bytes": MB if start > 0 else 0,
                "background": False,
            },
        )
        readahead = calls(self.engine, "POST", "/t/1/readahead")
        self.assertEqual(readahead[-1][2], {"bytes": max(READ_AHEAD, 3 * MB)})
        self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 5))
        done, needed, ready = s.prebuffer_status()
        self.assertEqual(done, needed)
        self.assertEqual(needed, min(first.size, MB) + (MB if start > 0 else 0))

        data = self.source(first.path)
        self.assertEqual(s.read(100, 5000), data[100:5100])
        self.assertEqual(s.read(first.size - 10, 100), data[-10:])
        request = urllib.request.Request(
            s.stream_url(), headers={"Range": "bytes=7-20"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.read(), data[7:21])
        self.assertTrue(s.stream_url().endswith("/Show%20-%2001.mkv"))
        external = s.stream_url(client="external")
        self.assertTrue(external.endswith("/Show%20-%2001.mkv?client=external"))
        with urllib.request.urlopen(external, timeout=5) as response:
            self.assertEqual(response.read(), data)

        s.prefetch(videos[1])
        s.prefetch(videos[1])  # (the player calls it again and again)
        background = [
            c for c in calls(self.engine, "POST", "/t/1/preload") if c[2]["background"]
        ]
        self.assertEqual(len(background), 1)
        self.assertEqual(background[0][2]["file"], videos[1].index)

        s.set_duration(1000)  # 1 s: the read-ahead covers 60 s of it
        self.assertTrue(s.wait_idle())
        self.assertEqual(
            calls(self.engine, "POST", "/t/1/readahead")[-1][2],
            {"bytes": max(READ_AHEAD, 3 * MB, first.size * 60)},
        )
        self.assertEqual(
            set(s.stats()), {"speed_mb", "peers", "seeds", "downloaded_pct"}
        )

        s.select(videos[1])  # the old preload and the prefetch are cancelled
        self.assertTrue(s.wait_idle())
        self.assertEqual(len(calls(self.engine, "POST", "/p/")), 2)
        self.assertEqual(s.read(0, 10), self.source(videos[1].path)[:10])

        s.close(delete_files=True)
        self.assertTrue(s.closed)
        self.assertFalse((self.cache / f"{self.key}.go").exists())
        with self.assertRaises(StreamClosedError):
            s.read(0, 10)

    def test_read_is_cancelled_by_episode_switch(self):
        s = self.session()
        videos = s.video_files()
        s.select(videos[0])
        cancelled = threading.Event()
        self.assertEqual(
            s.read(0, 1, cancelled.is_set), self.source(videos[0].path)[:1]
        )
        cancelled.set()
        with self.assertRaises(StreamClosedError):
            s.read(0, 1, cancelled.is_set)

    def test_keep_files_on_close(self):
        s = self.session()
        s.close(delete_files=False)
        self.assertTrue((self.cache / f"{self.key}.go").is_dir())

    def test_reopens_after_engine_restart(self):
        s = self.session()
        video = s.video_files()[1]
        s.select(video)
        url = s.stream_url()
        kill(self.engine)
        self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 10))
        self.assertEqual(self.engine.generation, 2)
        log = engine_log(self.engine)  # the new process's
        self.assertEqual([e[0] for e in log if e[1] == "/open"], ["POST"])
        preloads = [e[2] for e in log if e[1].endswith("/preload")]
        self.assertEqual(preloads[0]["file"], video.index)
        self.assertNotEqual(s.stream_url(), url)
        self.assertEqual(s.read(5, 5), self.source(video.path)[5:10])

    def test_old_preload_isnt_cancelled_on_a_restarted_engine(self):
        """After a restart the new process numbers preloads from 1 again, so
        cancelling an old id there would hit whatever has it (e.g. the
        warmer's preload)."""
        s = self.session()
        video = s.video_files()[0]
        s.select(video)
        self.assertTrue(s.wait_idle())
        self.assertIsNotNone(s._preload)
        old = s._preload
        kill(self.engine)
        self.engine.ensure()  # started again by someone else (the warmer)
        self.assertEqual(self.engine.generation, 2)
        s.select(s.video_files()[1])  # (GUI thread: an episode switch)
        self.assertTrue(s.wait_idle())
        self.assertTrue(wait_until(s._reopen_done.is_set, 10))
        self.assertEqual(calls(self.engine, "POST", f"/p/{old}/cancel"), [])

    def test_select_and_prebuffer_status_dont_wait_for_the_engine(self):
        """select(), prebuffer_status() and set_duration() run on the GUI
        thread: they make no engine request there (one can take up to
        REQUEST_TIMEOUT when the engine hangs)."""
        s = self.session()
        videos = s.video_files()
        s.select(videos[0])
        self.assertTrue(s.wait_idle())
        self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 5))
        old = s._preload
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.engine.request
        on_gui_thread = []

        def request(method, path, *args, **kwargs):
            if threading.current_thread() is threading.main_thread():
                on_gui_thread.append(path)
            if "/preload" in path or "/readahead" in path or path.startswith("/p/"):
                gate.wait(5)  # a hanging engine
            return real(method, path, *args, **kwargs)

        with mock.patch.object(self.engine, "request", request):
            t = time.monotonic()
            s.select(videos[1])
            self.assertEqual(s.prebuffer_status(), (0, 0, False))  # (new file)
            s.set_duration(1000)
            self.assertLess(time.monotonic() - t, 0.5)
            self.assertIs(s.file, videos[1])  # recorded at once
            gate.set()
            self.assertTrue(s.wait_idle())
            self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 5))
        self.assertEqual(on_gui_thread, [])
        urgent = [
            c[2]
            for c in calls(self.engine, "POST", "/t/1/preload")
            if not c[2]["background"]
        ]
        self.assertEqual(urgent[-1]["file"], videos[1].index)
        self.assertTrue(calls(self.engine, "POST", f"/p/{old}/cancel"))

    def test_tight_prebuffer_polling_keeps_one_refresh_and_one_preload(self):
        """prebuffer_status() starts its refresh on a thread of its own: a
        caller polling it in a tight loop (right after select(), while the
        engine is slow) must get one refresh thread at a time, not one per
        call, and the refresh racing with select()'s own thread must not
        start the file's urgent preload twice."""
        s = self.session()
        video = s.video_files()[0]
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.engine.request

        def request(method, path, *args, **kwargs):
            if "/preload" in path or path.startswith("/p/"):
                gate.wait(5)  # a slow engine
            return real(method, path, *args, **kwargs)

        def refreshing():
            return sum(
                1 for t in threading.enumerate() if t.name == "go-stream-prebuffer"
            )

        with mock.patch.object(self.engine, "request", request):
            s.select(video)
            most = 0
            for _ in range(300):
                self.assertEqual(s.prebuffer_status(), (0, 0, False))
                most = max(most, refreshing())
            self.assertLessEqual(most, 1)
            gate.set()
            self.assertTrue(s.wait_idle())
            self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 5))
        self.assertTrue(wait_until(lambda: refreshing() == 0, 5))
        urgent = [
            c[2]
            for c in calls(self.engine, "POST", "/t/1/preload")
            if not c[2]["background"]
        ]
        self.assertEqual(len(urgent), 1, urgent)


class MagnetForms(FakeEngineCase):
    """The info hash comes from release-picker's info_hash_of: an upper-case
    hex magnet is the same torrent (same cache entry), and a link that is no
    magnet is refused before the engine is asked."""

    def test_upper_case_hex_and_not_a_magnet(self):
        save_metadata(self.cache, self.info)
        self.magnet = f"magnet:?xt=urn:btih:{self.key.upper()}&dn=Show"
        s = self.session()
        self.assertEqual(s.info_hash, self.key)
        self.assertEqual(s.cache_entry(), f"{self.key}.go")
        self.assertEqual(len(s.video_files()), 3)
        opens = len(calls(self.engine, "POST", "/open"))
        for link in ("", "not a magnet", "magnet:?xt=urn:btih:zz", "magnet:?dn=x"):
            with self.subTest(link=link), self.assertRaises(go_engine.EngineError):
                GoStreamSession(self.engine, link, self.cache)
        self.assertEqual(len(calls(self.engine, "POST", "/open")), opens)


class Opening(FakeEngineCase):
    def test_nyaa_torrent_added_by_a_second_open(self):
        """Opens with the magnet at once; Nyaa's .torrent, when it comes, is
        given by a second open whose handle is closed again right away."""
        gate = threading.Event()
        self.addCleanup(gate.set)

        def fetch(url, magnet, cache_dir, key):
            gate.wait(5)
            save_metadata(cache_dir, self.info)
            return go_engine.saved_torrent(cache_dir / ".meta", key)

        with mock.patch.object(go_engine, "fetch_torrent_bytes", fetch):
            t = time.monotonic()
            s = GoStreamSession(
                self.engine, self.magnet, self.cache, torrent_url="https://nyaa.si/x"
            )
            self.addCleanup(s.close)
            self.assertLess(time.monotonic() - t, 0.2)
            # Open before the .torrent is here, with the magnet only
            self.assertTrue(s._opened.wait(5))
            self.assertEqual(s.open_error, "")
            (first,) = calls(self.engine, "POST", "/open")
            self.assertNotIn("torrent", first[2])
            self.assertEqual(first[2]["trackers"], go_engine.extra_trackers())
            self.assertFalse(s.has_metadata())  # (the fake gets none from peers)
            handle = s._handle

            gate.set()
            self.assertTrue(wait_until(s.has_metadata, 10), s.open_error)
            self.assertTrue(wait_until(lambda: calls(self.engine, "POST", "/t/"), 5))
        opens = calls(self.engine, "POST", "/open")
        self.assertEqual(len(opens), 2)
        self.assertIn("torrent", opens[1][2])
        self.assertEqual(opens[1][2]["magnet"], self.magnet)
        # The extra handle is closed at once, keeping the data; ours stays
        closes = calls(self.engine, "POST", "/t/")
        extra = ["POST", f"/t/{handle + 1}/close", {"delete": False}]
        self.assertEqual(closes, [extra])
        self.assertEqual(s._handle, handle)
        self.assertEqual(self.engine.request("GET", "/status")["open_handles"], 1)
        videos = s.video_files()
        s.select(videos[0])
        self.assertEqual(s.read(0, 10), self.source(videos[0].path)[:10])
        s.close(delete_files=True)
        self.assertFalse((self.cache / f"{self.key}.go").exists())

    def test_slow_nyaa_doesnt_delay_the_open(self):
        gate = threading.Event()
        fetched = threading.Event()
        self.addCleanup(gate.set)

        def fetch(*args):
            gate.wait(5)
            fetched.set()
            return None  # Nyaa failed: peers will send the file list

        with mock.patch.object(go_engine, "fetch_torrent_bytes", fetch):
            s = GoStreamSession(
                self.engine, self.magnet, self.cache, torrent_url="https://nyaa.si/x"
            )
            self.addCleanup(s.close)
            self.assertTrue(s._opened.wait(5))  # (the fetch is still blocked)
            self.assertEqual(s.open_error, "")
            (open_call,) = calls(self.engine, "POST", "/open")
            self.assertNotIn("torrent", open_call[2])
            gate.set()
            self.assertTrue(fetched.wait(5))
            time.sleep(0.2)
        self.assertEqual(len(calls(self.engine, "POST", "/open")), 1)
        self.assertFalse(s.has_metadata())  # (peers would send it)

    def test_torrent_arriving_after_close_isnt_opened(self):
        gate = threading.Event()
        fetched = threading.Event()
        self.addCleanup(gate.set)

        def fetch(url, magnet, cache_dir, key):
            gate.wait(5)
            save_metadata(cache_dir, self.info)
            fetched.set()
            return go_engine.saved_torrent(cache_dir / ".meta", key)

        with mock.patch.object(go_engine, "fetch_torrent_bytes", fetch):
            s = GoStreamSession(
                self.engine, self.magnet, self.cache, torrent_url="https://nyaa.si/x"
            )
            self.assertTrue(s._opened.wait(5))
            s.close(delete_files=True)
            gate.set()
            self.assertTrue(fetched.wait(5))
            time.sleep(0.2)
        self.assertEqual(len(calls(self.engine, "POST", "/open")), 1)
        self.assertEqual(self.engine.request("GET", "/status")["open_handles"], 0)
        self.assertFalse((self.cache / f"{self.key}.go").exists())

    def test_close_while_opening_leaves_no_handle(self):
        """close() right after the constructor, the open still on its way:
        whichever comes first, the engine is left with no open handle (a
        leaked one would keep the torrent running and its data in the cache)."""
        self.engine.ensure()
        for _ in range(5):
            s = GoStreamSession(self.engine, self.magnet, self.cache)
            s.close(delete_files=True)
            self.assertTrue(s._opened.wait(5))
            self.assertFalse(s.has_metadata())
        self.assertEqual(self.engine.request("GET", "/status")["open_handles"], 0)
        opens = len(calls(self.engine, "POST", "/open"))
        closes = [c for c in calls(self.engine, "POST", "/t/") if "/close" in c[1]]
        self.assertEqual(len(closes), opens)
        self.assertFalse((self.cache / f"{self.key}.go").exists())


class NoBlockingOnTheEngine(FakeEngineCase):
    """GUI-thread calls never wait for an engine request held under a lock or
    for an engine start; transient open failures are retried; each reading
    thread is a client of its own; the warmer's dropped torrents stay out of
    the cache trimming until their close is done."""

    def setUp(self):
        super().setUp()
        save_metadata(self.cache, self.info)

    def blocking_open(self, gate, which=lambda torrent: True):
        """go_engine.open_torrent, held at `gate` when which(torrent)."""
        real = go_engine.open_torrent
        held = threading.Event()

        def open_torrent(engine, magnet, torrent):
            if which(torrent):
                held.set()
                gate.wait(5)
            return real(engine, magnet, torrent)

        patcher = mock.patch.object(go_engine, "open_torrent", open_torrent)
        patcher.start()
        self.addCleanup(patcher.stop)
        return held

    def test_close_doesnt_wait_for_the_open(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        held = self.blocking_open(gate)
        self.engine.ensure()
        s = GoStreamSession(self.engine, self.magnet, self.cache)
        self.assertTrue(held.wait(5))
        t = time.monotonic()
        s.close(delete_files=True)
        self.assertLess(time.monotonic() - t, 0.5)
        gate.set()
        self.assertTrue(s._opened.wait(5))  # (set once the late close is done)
        self.assertEqual(self.engine.request("GET", "/status")["open_handles"], 0)
        self.assertFalse((self.cache / f"{self.key}.go").exists())

    def test_close_during_the_torrent_handover_still_deletes(self):
        """close(delete=True) while _add_torrent's extra handle is being opened:
        returns at once, and the data is still deleted (ours is the last close)."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        held = self.blocking_open(gate, which=lambda torrent: torrent is not None)
        (self.cache / ".meta" / f"{self.key}.torrent").unlink()  # opens by magnet

        def fetch(url, magnet, cache_dir, key):
            save_metadata(cache_dir, self.info)
            return go_engine.saved_torrent(cache_dir / ".meta", key)

        with mock.patch.object(go_engine, "fetch_torrent_bytes", fetch):
            s = GoStreamSession(
                self.engine, self.magnet, self.cache, torrent_url="https://nyaa.si/x"
            )
            self.assertTrue(held.wait(5))
            t = time.monotonic()
            s.close(delete_files=True)
            self.assertLess(time.monotonic() - t, 0.5)
            # Deferred to _add_torrent: the cache trimming keeps it meanwhile
            entry = f"{self.key}.go"
            self.assertEqual(self.engine.closing_cache_entries(), {entry})
            gate.set()
            self.assertTrue(
                wait_until(
                    lambda: self.engine.request("GET", "/status")["open_handles"] == 0,
                    5,
                )
            )
            self.assertTrue(
                wait_until(lambda: not self.engine.closing_cache_entries(), 5)
            )
        closes = [c for c in calls(self.engine, "POST", "/t/") if "/close" in c[1]]
        self.assertEqual([c[2] for c in closes], [{"delete": False}, {"delete": True}])
        self.assertFalse((self.cache / f"{self.key}.go").exists())

    def test_gui_calls_dont_start_the_engine_after_a_crash(self):
        s = self.session()
        video = s.video_files()[0]
        s.select(video)
        real = self.engine._launch

        def slow_launch():
            time.sleep(1.5)  # a slow handshake
            return real()

        with mock.patch.object(self.engine, "_launch", slow_launch):
            kill(self.engine)
            t = time.monotonic()
            with self.assertRaises(go_engine.EngineRestartingError):
                s.stream_url(client="player")
            self.assertEqual(s.stats()["peers"], 0)
            self.assertFalse(s.prebuffer_status()[2])
            s.select(video)
            self.assertLess(time.monotonic() - t, 1.0)
            # Opened again in the background, the file set up again
            self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 15))
        self.assertEqual(self.engine.generation, 2)
        self.assertIn("/stream/", s.stream_url(client="player"))
        self.assertEqual(s.read(5, 5), self.source(video.path)[5:10])

    def test_ensure_without_wait_during_a_start(self):
        real = self.engine._launch
        started = threading.Event()

        def slow_launch():
            started.set()
            time.sleep(1.0)
            return real()

        with mock.patch.object(self.engine, "_launch", slow_launch):
            starter = threading.Thread(target=self.engine.ensure)
            starter.start()
            self.assertTrue(started.wait(5))
            t = time.monotonic()
            with self.assertRaises(go_engine.EngineRestartingError):
                self.engine.ensure(wait=False)
            with self.assertRaises(go_engine.EngineRestartingError):
                self.engine.request("GET", "/status", start=False)
            self.assertLess(time.monotonic() - t, 0.5)
            self.assertGreater(self.engine.ensure()[0], 0)  # waits for it
            starter.join(5)
        self.assertEqual(self.engine.generation, 1)

    def test_open_is_retried_while_the_engine_restarts(self):
        self.engine.ensure()
        kill(self.engine)
        # A start this soon after the last one is refused ("restarting")
        with (
            mock.patch.object(go_engine, "RESTART_EVERY", 1.0),
            mock.patch.object(go_engine, "OPEN_RETRY_DELAYS", (0.3,) * 8),
        ):
            s = GoStreamSession(self.engine, self.magnet, self.cache)
            self.addCleanup(s.close)
            self.assertTrue(wait_until(s.has_metadata, 10), s.open_error)
        self.assertEqual(s.open_error, "")
        self.assertEqual(self.engine.generation, 2)

    def test_open_error_once_the_retries_ran_out(self):
        tries = []

        def open_torrent(*args):
            tries.append(1)
            raise go_engine.EngineRestartingError("the torrent engine is starting")

        with (
            mock.patch.object(go_engine, "open_torrent", open_torrent),
            mock.patch.object(go_engine, "OPEN_RETRY_DELAYS", (0.01, 0.01)),
        ):
            s = GoStreamSession(self.engine, self.magnet, self.cache)
            self.addCleanup(s.close)
            self.assertTrue(s._opened.wait(5))
        self.assertEqual(len(tries), 3)
        self.assertIn("starting", s.open_error)

    def test_each_reading_thread_is_a_client_of_its_own(self):
        s = self.session()
        video = s.video_files()[0]
        s.select(video)
        results = []
        both = threading.Barrier(2)  # both alive at once: two thread idents

        def read():
            both.wait(5)
            results.append(s.read(0, 10))
            both.wait(5)

        threads = [threading.Thread(target=read) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(results, [self.source(video.path)[:10]] * 2)
        clients = {
            c[1].partition("?client=")[2] for c in calls(self.engine, "GET", "/stream/")
        }
        self.assertEqual(len(clients), 2, clients)
        self.assertTrue(all(c.startswith("read-") for c in clients), clients)

    def test_dropped_warm_torrent_kept_until_its_close_is_done(self):
        warmer = GoWarmer(self.engine, self.cache, lambda: MB, lambda: True)
        self.addCleanup(warmer.close)
        warmer.warm(self.magnet, None)
        self.assertTrue(wait_until(lambda: self.key in warmer._pool, 10))
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.engine.request

        def request(method, path, *args, **kwargs):
            if path.endswith("/close"):
                gate.wait(5)
            return real(method, path, *args, **kwargs)

        entry = f"{self.key}.go"
        with mock.patch.object(self.engine, "request", request):
            warmer.discard(self.magnet)
            self.assertNotIn(self.key, warmer._pool)
            time.sleep(0.2)
            self.assertEqual(warmer.cache_entries(), {entry})  # still open there
            gate.set()
            self.assertTrue(wait_until(lambda: not warmer.cache_entries(), 5))
        self.assertTrue(calls(self.engine, "POST", "/t/1/close"))

    def test_late_close_keeps_the_cache_entry_until_done(self):
        """close() while the open is on its way returns at once; the engine
        closes (and deletes) it later. Until then its entry is in
        closing_cache_entries() (MainWindow's prune keeps it: with the cache
        off it would delete the folder the engine still has open), and once
        done on_late_close_done is called (MainWindow prunes again)."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        held = self.blocking_open(gate)
        done = []
        self.engine.on_late_close_done = lambda: done.append(
            self.engine.closing_cache_entries()
        )
        self.engine.ensure()
        s = GoStreamSession(self.engine, self.magnet, self.cache)
        self.assertTrue(held.wait(5))
        s.close(delete_files=True)
        entry = f"{self.key}.go"
        self.assertEqual(self.engine.closing_cache_entries(), {entry})
        time.sleep(0.2)
        self.assertEqual(self.engine.closing_cache_entries(), {entry})
        self.assertEqual(done, [])
        gate.set()
        self.assertTrue(wait_until(lambda: done, 5))
        self.assertEqual(done, [set()])  # (released before the callback)
        self.assertEqual(self.engine.closing_cache_entries(), set())
        self.assertEqual(self.engine.request("GET", "/status")["open_handles"], 0)
        self.assertFalse((self.cache / entry).exists())

    def test_close_of_an_open_stream_isnt_late(self):
        s = self.session()
        s.close(delete_files=False)
        self.assertEqual(self.engine.closing_cache_entries(), set())
        self.assertFalse(s._late_close)


class _StubEngine:
    """Answers check_health's requests from `stats`; records what was asked."""

    generation = 1

    def __init__(self):
        self.stats = {}
        self.asked = []

    def running(self):
        return True

    def request(self, method, path, body=None, **kwargs):
        self.asked.append((method, path))
        return dict(self.stats) if "/stats" in path else {}


class Health(unittest.TestCase):
    def setUp(self):
        from nyaatorrent.streaming.engine import VideoFile

        self.engine = _StubEngine()
        key = "a" * 40
        self.s = GoStreamSession(
            self.engine, f"magnet:?xt=urn:btih:{key}", Path(helpers.TEMP),
            warm=WarmHandle(7, 1, key),
        )  # fmt: skip
        self.s.file = VideoFile(0, "Show/a.mkv", 1000)

    def stats(self, **values):
        self.engine.stats = {"peers": 0, "bytes_completed": 0, **values}

    def reannounces(self):
        return [a for a in self.engine.asked if a[1].endswith("/reannounce")]

    def test_stall_messages_and_rate_limited_reannounce(self):
        check = self.s._check_health
        self.stats()
        self.assertEqual(check(100.0), "no peers yet")
        grace = go_engine.STALL_GRACE
        self.assertEqual(check(100.0 + grace), "no peers, looking for more")
        self.assertEqual(len(self.reannounces()), 1)
        self.assertEqual(check(101.0 + grace), "no peers, looking for more")
        self.assertEqual(len(self.reannounces()), 1)  # not again so soon
        self.stats(peers=3)
        self.assertEqual(check(102.0 + grace), "peers send no data, looking for more")
        self.stats(peers=3, bytes_completed=500)
        self.assertEqual(check(103.0 + grace), "")
        self.stats(peers=3, bytes_completed=500)
        self.assertEqual(check(104.0 + grace), "")  # (stall starts counting again)
        self.assertEqual(
            check(104.0 + grace + go_engine.REANNOUNCE_EVERY + grace),
            "peers send no data, looking for more",
        )
        self.assertEqual(len(self.reannounces()), 2)

    def test_network_problem_and_finished(self):
        self.stats(waiting_for_network=True)
        self.assertEqual(self.s._check_health(1.0), "waiting for the network")
        self.stats(problem="disk full")
        self.assertEqual(self.s._check_health(2.0), "torrent engine problem: disk full")
        self.stats(file_bytes_completed=1000)
        self.assertEqual(self.s._check_health(3.0), "")

    def test_rate_limited(self):
        self.stats()
        self.assertEqual(self.s.check_health(), "no peers yet")
        asked = len(self.engine.asked)
        self.assertEqual(self.s.check_health(), "no peers yet")
        self.assertEqual(len(self.engine.asked), asked)

    def test_engine_gone(self):
        def fail(*args, **kwargs):
            raise EngineUnavailableError("the torrent engine stopped, restarting")

        self.engine.request = fail
        self.assertEqual(
            self.s.check_health(), "the torrent engine stopped, restarting"
        )
        self.assertEqual(self.s.stats()["peers"], 0)


class Warming(FakeEngineCase):
    def setUp(self):
        super().setUp()
        save_metadata(self.cache, self.info)
        self.warmer = GoWarmer(self.engine, self.cache, lambda: MB, lambda: True)
        self.addCleanup(self.warmer.close)

    def wait_primed(self, key):
        def primed():
            warm = self.warmer._pool.get(key)
            return warm is not None and warm.preload is not None

        self.assertTrue(wait_until(primed, 10))

    def test_warm_then_take_over_without_opening_again(self):
        self.warmer.warm(self.magnet, None, "Show/Show - 02.mkv", 0.0)
        self.wait_primed(self.key)
        self.assertEqual(self.warmer.cache_entries(), {f"{self.key}.go"})
        (preload,) = calls(self.engine, "POST", "/t/1/preload")
        self.assertTrue(preload[2]["background"])
        files = self.info.files()
        paths = [files.file_path(i) for i in range(files.num_files())]
        self.assertEqual(
            preload[2]["file"], paths.index(os.path.join("Show", "Show - 02.mkv"))
        )
        warm = self.warmer.take(self.magnet)
        self.assertEqual((warm.handle, warm.info_hash), (1, self.key))
        self.assertIsNone(self.warmer.take(self.magnet))  # handed over once
        s = GoStreamSession(self.engine, self.magnet, self.cache, warm=warm)
        self.addCleanup(s.close)
        self.assertTrue(s.has_metadata())
        s.select(s.video_files()[1])
        self.assertTrue(s.wait_idle())  # (the warm preload's cancel too)
        self.assertEqual(len(calls(self.engine, "POST", "/open")), 1)
        self.assertEqual(
            calls(self.engine, "POST", f"/p/{warm.preload}/cancel")[0][1],
            f"/p/{warm.preload}/cancel",
        )
        self.assertEqual(self.warmer.cache_entries(), set())

    def test_limits_idle_and_turned_off(self):
        magnets = [self.magnet]
        for i in range(1, 4):
            info, _ = make_torrent(self.dir / f"src{i}", NAMES[:2], seed=i + 1)
            save_metadata(self.cache, info)
            magnets.append(f"magnet:?xt=urn:btih:{info.info_hashes().v1}&dn=Show")
        for magnet in magnets:
            self.warmer.warm(magnet, None)
            self.assertTrue(wait_until(lambda: not self.warmer._pending, 10))
        self.assertEqual(len(self.warmer._pool), warmup.MAX_WARM)
        self.assertNotIn(self.key, self.warmer._pool)  # the oldest went
        self.assertTrue(wait_until(lambda: calls(self.engine, "POST", "/t/1/close"), 5))
        self.assertEqual(
            calls(self.engine, "POST", "/t/1/close")[0][2], {"delete": False}
        )
        oldest = min(self.warmer._pool.values(), key=lambda w: w.touched)
        oldest.touched -= warmup.IDLE_SECONDS + 1
        self.warmer.maintain()
        self.assertEqual(len(self.warmer._pool), warmup.MAX_WARM - 1)
        self.warmer._enabled = lambda: False
        self.warmer.maintain()
        self.assertEqual(self.warmer._pool, {})

        def closes():
            return [c for c in calls(self.engine, "POST", "/t/") if "/close" in c[1]]

        self.assertTrue(wait_until(lambda: len(closes()) == 4, 5), closes())

    def test_taken_while_opening_is_closed(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = warmup.fetch_torrent_bytes
        warmup.fetch_torrent_bytes = lambda *a: gate.wait(5) and real(*a)
        self.addCleanup(setattr, warmup, "fetch_torrent_bytes", real)
        self.warmer.warm(self.magnet, None)
        self.assertEqual(self.warmer.cache_entries(), {f"{self.key}.go"})
        self.assertIsNone(self.warmer.take(self.magnet))
        gate.set()
        self.assertTrue(wait_until(lambda: not self.warmer._pending, 10))
        self.assertEqual(self.warmer._pool, {})
        self.assertEqual(calls(self.engine, "POST", "/open"), [])  # never opened

    def test_engine_restart_drops_warm_handles(self):
        self.warmer.warm(self.magnet, None)
        self.wait_primed(self.key)
        kill(self.engine)
        self.engine.ensure()  # restarted: generation 2
        self.assertIsNone(self.warmer.take(self.magnet))
        self.warmer.warm(self.magnet, None)  # warms it again on the new one
        self.wait_primed(self.key)
        self.assertEqual(self.warmer._pool[self.key].generation, 2)

    def test_prime_skips_a_restarted_engine(self):
        """A warm handle of an older engine process isn't primed: handles are
        numbered per process, so its number may be another torrent's there."""
        self.warmer.warm(self.magnet, None)
        self.wait_primed(self.key)
        warm = self.warmer._pool[self.key]
        kill(self.engine)
        self.engine.ensure()  # restarted: generation 2
        warm.preload = None  # (as if it wasn't primed yet)
        self.warmer._prime(self.key, warm)
        self.assertIsNone(warm.preload)
        self.assertFalse(warm.priming)
        self.assertEqual(calls(self.engine, "GET", "/t/"), [])
        self.assertEqual(calls(self.engine, "POST", "/t/"), [])


class CacheTrimming(unittest.TestCase):
    """MainWindow keeps the entries of late Go closes and prunes once done."""

    def test_late_closes_are_kept_then_pruned(self):
        from types import SimpleNamespace

        from nyaatorrent.gui.main_window import MainWindow

        engine = EngineProcess(Path(helpers.TEMP) / "never-started")
        pruned = []
        window = SimpleNamespace(
            warmer=SimpleNamespace(cache_entries=lambda: {"warm.go"}),
            engine=engine,
            _player=None,
            _closed=False,
            _prune_stream_cache=lambda: pruned.append(
                MainWindow._active_cache_entries(window)
            ),
        )
        engine.on_late_close_done = lambda: MainWindow._on_late_close_done(window)
        engine._closing_begin("late.go")
        self.assertEqual(
            MainWindow._active_cache_entries(window), {"warm.go", "late.go"}
        )
        engine._closing_end("late.go")
        self.assertEqual(pruned, [{"warm.go"}])  # pruned again, without it
        window._closed = True  # (closeEvent: no more prunes)
        engine._closing_begin("late.go")
        engine._closing_end("late.go")
        self.assertEqual(len(pruned), 1)


class _GoLikeStream:
    """What PlayerView sees of a GoStreamSession; never ready to play."""

    info_hash = "b" * 40
    shared = False

    def __init__(self, open_error=""):
        from nyaatorrent.streaming.engine import VideoFile

        self.open_error = open_error
        self.videos = [
            VideoFile(0, "Show/1.mkv", 10 * MB),
            VideoFile(1, "Show/2.mkv", MB),
        ]
        self.file = None
        self.closed = False
        self.closed_with = None
        self.clients = []  # stream_url's client arguments
        self.restarting = False  # stream_url raises, as while the engine restarts

    def has_metadata(self):
        return not self.open_error

    def video_files(self):
        return self.videos

    def select(self, video, start_fraction=0.0):
        self.file = video

    def stream_url(self, client=None):
        self.clients.append(client)
        if self.restarting:
            raise go_engine.EngineRestartingError("the torrent engine is restarting")
        url = f"http://127.0.0.1:1/token/stream/1/{self.file.index}/x.mkv"
        return url + (f"?client={client}" if client else "")

    def cache_entry(self):
        return f"{self.info_hash}.go"

    def prebuffer_status(self):
        return 0, MB, False

    def stats(self):
        return {"speed_mb": 0.0, "peers": 0, "seeds": 0, "downloaded_pct": 0.0}

    def check_health(self):
        return ""

    def prefetch(self, video):
        pass

    def close(self, delete_files=True):
        self.closed, self.closed_with = True, delete_files


class _GoLikeBackgroundStream(_GoLikeStream):
    """As GoStreamSession: select() never blocks, the status thread asks for
    the prebuffer status (refresh_prebuffer_status)."""

    background_requests = True

    def __init__(self):
        super().__init__()
        self.refreshed_on = []  # threads refresh_prebuffer_status ran on

    def refresh_prebuffer_status(self):
        self.refreshed_on.append(threading.current_thread())
        return self.prebuffer_status()


class PlayerWithGoStream(unittest.TestCase):
    """PlayerView plays the engine's URL itself (no StreamServer token), uses
    the stream's cache entry and shows an open error (Qt engine, no media)."""

    def setUp(self):
        from helpers.qt import catch_errors, muted_players, qt_app

        from nyaatorrent.gui.settings import DEFAULT_SETTINGS, PLAYER_QT
        from nyaatorrent.streaming.server import StreamServer

        qt_app()
        self.enterContext(muted_players())
        self.errors = self.enterContext(catch_errors())
        self.server = StreamServer()
        self.addCleanup(self.server.shutdown)
        self.settings = dict(DEFAULT_SETTINGS, video_player=PLAYER_QT)

    def view(self, stream):
        from helpers.qt import offscreen

        from nyaatorrent.streaming.player import PlayerView

        v = offscreen(PlayerView(stream, self.server, "Test", settings=self.settings))
        v.show()
        self.addCleanup(v.deleteLater)
        self.addCleanup(v.stop)
        return v

    def test_engine_url_episode_switch_and_cache_entry(self):
        from helpers.qt import wait_for

        from nyaatorrent.streaming.player import PLAYER_PAGE

        stream = _GoLikeStream()
        v = self.view(stream)
        self.assertTrue(wait_for(lambda: v.pages.currentIndex() == PLAYER_PAGE, 5))
        self.assertEqual(v._url, stream.stream_url(client="player"))
        self.assertTrue(v._url.endswith("/0/x.mkv?client=player"))
        self.assertNotIn(None, stream.clients)
        v.play_episode("Show/2.mkv")
        self.assertIs(stream.file, stream.videos[1])
        self.assertTrue(v._url.endswith("/1/x.mkv?client=player"))
        # "Open in VLC/mpv" gets a URL of its own
        with mock.patch(
            "nyaatorrent.streaming.player.open_in_player"
        ) as open_in_player:
            v._open_external("vlc.exe")
        open_in_player.assert_called_once_with(
            "vlc.exe", "http://127.0.0.1:1/token/stream/1/1/x.mkv?client=external"
        )
        v._external_process = None  # (a mock: stop() would ask about it)
        self.assertEqual(self.server._httpd.streams, {})  # never registered
        self.assertEqual(v.cache_entry(), f"{stream.info_hash}.go")
        v.stop()
        self.assertEqual(stream.closed_with, True)
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_episode_switch_doesnt_wait_for_the_status_thread(self):
        """On a Go stream PlayerView._start doesn't take the status thread's
        lock (held there across engine requests, up to REQUEST_TIMEOUT each)
        and asks for the prebuffer status on that thread only."""
        from helpers.qt import wait_for

        from nyaatorrent.streaming.player import PLAYER_PAGE

        stream = _GoLikeBackgroundStream()
        v = self.view(stream)
        self.assertTrue(wait_for(lambda: v.pages.currentIndex() == PLAYER_PAGE, 5))
        held, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold():
            with v._poller.lock:  # as if busy with a hanging engine request
                held.set()
                release.wait(10)

        threading.Thread(target=hold, daemon=True).start()
        self.assertTrue(held.wait(5))
        t = time.monotonic()
        v.play_episode("Show/2.mkv")
        self.assertLess(time.monotonic() - t, 0.5)
        self.assertIs(stream.file, stream.videos[1])
        release.set()
        self.assertTrue(wait_for(lambda: stream.refreshed_on, 5))
        self.assertNotIn(threading.main_thread(), stream.refreshed_on)
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_open_error_is_shown(self):
        from helpers.qt import wait_for

        v = self.view(_GoLikeStream(open_error="the torrent engine is missing"))
        self.assertTrue(
            wait_for(lambda: "engine is missing" in v.loading_label.text(), 5)
        )

    def waiting_view(self, cleanup=True):
        """A PlayerView whose load found the engine restarting: it waits and
        asks for the URL again every RECONNECT_DELAY_MS (50 ms here). The
        player itself is never given a source."""
        from helpers.qt import offscreen, wait_for

        from nyaatorrent.streaming import player as player_mod
        from nyaatorrent.streaming.player import PLAYER_PAGE, PlayerView

        stream = _GoLikeStream()
        if cleanup:
            v = self.view(stream)
        else:
            v = PlayerView(stream, self.server, "Test", settings=self.settings)
            offscreen(v).show()
        self.assertTrue(wait_for(lambda: v.pages.currentIndex() == PLAYER_PAGE, 5))
        patcher = mock.patch.object(player_mod, "RECONNECT_DELAY_MS", 50)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("setSource", "play"):  # no real connection to port 1
            p = mock.patch.object(v.player, name)
            p.start()
            self.addCleanup(p.stop)
        stream.restarting = True
        v._load_media(0)
        self.assertEqual(v._playback_error, "Waiting for the torrent engine...")
        return v, stream

    def test_waits_for_a_restarting_engine_then_loads(self):
        from helpers.qt import wait_for

        v, stream = self.waiting_view()
        v.player.setSource.assert_not_called()
        asked = len(stream.clients)
        self.assertTrue(wait_for(lambda: len(stream.clients) >= asked + 2, 5))
        v.player.play.assert_not_called()  # still waiting, asked again
        stream.restarting = False
        self.assertTrue(wait_for(lambda: v.player.play.called, 5))
        self.assertIsNone(v._playback_error)
        self.assertTrue(v._url.endswith("/0/x.mkv?client=player"))
        asked = len(stream.clients)
        wait_for(lambda: False, 0.3)
        self.assertEqual(len(stream.clients), asked)  # loaded: no more asking
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_engine_retry_ends_with_stop(self):
        from helpers.qt import wait_for

        v, stream = self.waiting_view()
        self.assertTrue(v.stop())
        asked = len(stream.clients)
        wait_for(lambda: False, 0.4)
        self.assertEqual(len(stream.clients), asked)
        v.player.play.assert_not_called()
        self.assertEqual(self.errors, [], "\n".join(self.errors))

    def test_engine_retry_ends_with_the_deleted_player(self):
        """Deleted while the retry is pending (without stop(), so only the
        timer's tie to the widget ends it): it must not fire into it."""
        import shiboken6
        from helpers.qt import qt_warnings, wait_for
        from PySide6.QtCore import QCoreApplication, QEvent

        v, stream = self.waiting_view(cleanup=False)
        poller = v._poller
        self.addCleanup(poller.stop)
        asked = len(stream.clients)
        with qt_warnings() as warnings:
            v.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(shiboken6.isValid(v))
            wait_for(lambda: False, 0.4)
        self.assertEqual(len(stream.clients), asked)
        self.assertEqual(self.errors, [], "\n".join(self.errors))
        self.assertEqual(warnings, [])


# ── The real engine ───────────────────────────────────────────────────────────


def real_engine(cache: Path) -> EngineProcess:
    exe = go_engine.engine_exe()
    if exe is None:
        raise unittest.SkipTest("the torrent-engine package (its exe) isn't installed")
    # Bound to 127.0.0.1: nothing leaves the machine (DHT bootstrap fails)
    return EngineProcess(
        cache,
        state_dir=cache.parent / "state",
        exe=exe,
        extra_args=["-bind", "127.0.0.1"],
    )


@helpers.slow
class RealEngine(unittest.TestCase):
    """The real exe against a local seeder (via a local tracker)."""

    def setUp(self):
        from helpers.seeder import LocalSeeder, LocalTracker, make_offline

        make_offline()
        self.dir = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        self.cache = self.dir / "streams"
        self.engine = real_engine(self.cache)
        self.addCleanup(self.engine.shutdown)
        files = (("Show - 01.mkv", 6 * MB + 77), ("Show - 02.mkv", 5 * MB + 11))
        self.seeder = LocalSeeder(files=files, rate=8 * MB, piece=256 * 1024, seed=7)
        self.addCleanup(self.seeder.close)
        self.tracker = LocalTracker([("127.0.0.1", self.seeder.port)])
        self.addCleanup(self.tracker.close)
        self.magnet = self.tracker.magnet_for(self.seeder)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_handshake_and_status(self):
        status = self.engine.request("GET", "/status")
        self.assertTrue(status["running"], status)
        self.assertTrue(self.engine.version)
        proc = self.engine._proc
        proc.stdin.close()
        self.assertIsNotNone(proc.wait(15))

    def test_stream_from_local_seeder(self):
        (self.cache / ".meta").mkdir(parents=True)
        (self.cache / ".meta" / f"{self.seeder.info_hash}.torrent").write_bytes(
            self.seeder.torrent_bytes
        )
        s = GoStreamSession(self.engine, self.magnet, self.cache, prebuffer=MB)
        self.addCleanup(s.close)
        self.assertTrue(wait_until(s.has_metadata, 20), s.open_error)
        videos = s.video_files()
        self.assertEqual([v.name for v in videos], ["Show - 01.mkv", "Show - 02.mkv"])
        s.select(videos[0])
        self.assertTrue(
            wait_until(lambda: s.prebuffer_status()[2], 60), s.check_health()
        )
        data = self.seeder.data("Show - 01.mkv")
        for offset in (0, 3 * MB + 5, len(data) - 1000):
            self.assertEqual(s.read(offset, 1000), data[offset : offset + 1000])
        s.prefetch(videos[1])
        self.assertTrue(wait_until(lambda: s.stats()["downloaded_pct"] > 0, 30))
        entry = self.cache / s.cache_entry()
        self.assertTrue(entry.is_dir())
        s.close(delete_files=True)
        self.assertTrue(wait_until(lambda: not entry.exists(), 15))

    def test_whole_episode_counts_as_downloaded(self):
        """file_bytes_completed counts hash-checked pieces only: it never
        passes the file's size, and reaches it once the episode was read to
        its end (its last piece is shared with the next file)."""
        (self.cache / ".meta").mkdir(parents=True)
        (self.cache / ".meta" / f"{self.seeder.info_hash}.torrent").write_bytes(
            self.seeder.torrent_bytes
        )
        s = GoStreamSession(self.engine, self.magnet, self.cache, prebuffer=MB)
        self.addCleanup(s.close)
        self.assertTrue(wait_until(s.has_metadata, 20), s.open_error)
        video = s.video_files()[0]
        s.select(video)
        self.assertTrue(
            wait_until(lambda: s.prebuffer_status()[2], 60), s.check_health()
        )
        data = self.seeder.data(video.name)
        self.assertEqual(len(data), video.size)
        got = bytearray()
        while len(got) < video.size:
            chunk = s.read(len(got), MB)
            self.assertTrue(chunk)
            got += chunk
        self.assertEqual(bytes(got), data)

        def completed() -> int:
            path = f"/t/{s._handle}/stats?file={video.index}"
            return self.engine.request("GET", path)["file_bytes_completed"]

        self.assertTrue(wait_until(lambda: completed() >= video.size, 30), completed())
        self.assertEqual(completed(), video.size)
        self.assertEqual(s.stats()["downloaded_pct"], 100.0)
        s._next_health_check = 0.0
        self.assertEqual(s.check_health(), "")

    def test_warm_then_watch(self):
        warmer = GoWarmer(self.engine, self.cache, lambda: MB, lambda: True)
        self.addCleanup(warmer.close)
        warmer.warm(self.magnet, None)
        self.assertTrue(wait_until(lambda: (warmer.maintain() or True) and any(
            w.preload is not None for w in warmer._pool.values()), 60))  # fmt: skip
        warm = warmer.take(self.magnet)
        self.assertIsNotNone(warm)
        s = GoStreamSession(
            self.engine, self.magnet, self.cache, prebuffer=MB, warm=warm
        )
        self.addCleanup(s.close)
        self.assertTrue(wait_until(s.has_metadata, 10))
        s.select(s.video_files()[0])
        self.assertTrue(wait_until(lambda: s.prebuffer_status()[2], 60))
        url = s.stream_url()
        with urllib.request.urlopen(url, timeout=30) as response:
            self.assertEqual(
                response.read(4096), self.seeder.data("Show - 01.mkv")[:4096]
            )
        self.assertEqual(json.loads(json.dumps(s.stats()))["peers"] >= 0, True)

    def test_magnet_peers_without_a_tracker(self):
        """The magnet's x.pe peer alone (no tracker, no DHT) is enough."""
        s = GoStreamSession(self.engine, self.seeder.magnet, self.cache, prebuffer=MB)
        self.addCleanup(s.close)
        self.assertTrue(wait_until(s.has_metadata, 30), s.open_error)
        self.assertEqual(self.tracker.announces, 0)
        stats = self.engine.request("GET", f"/t/{s._handle}/stats")
        self.assertEqual(stats["metadata_from"], "peers", stats)
        video = s.video_files()[0]
        s.select(video)
        self.assertTrue(
            wait_until(lambda: s.prebuffer_status()[2], 60), s.check_health()
        )
        self.assertEqual(s.read(0, 1000), self.seeder.data(video.name)[:1000])

    def test_torrent_from_a_second_open(self):
        """No peers at all: the file list comes from the .torrent handed over
        by a second open, which is also saved for next time (readable by
        libtorrent: the cache trimming groups it with the data)."""
        import libtorrent as lt

        key = self.seeder.info_hash
        magnet = f"magnet:?xt=urn:btih:{key}"
        gate = threading.Event()
        self.addCleanup(gate.set)

        def fetch(url, magnet, cache_dir, info_hash):
            gate.wait(10)
            return self.seeder.torrent_bytes

        with mock.patch.object(go_engine, "fetch_torrent_bytes", fetch):
            s = GoStreamSession(
                self.engine, magnet, self.cache, torrent_url="https://nyaa.si/x"
            )
            self.addCleanup(s.close)
            self.assertTrue(s._opened.wait(25), "the open didn't finish")
            self.assertEqual(s.open_error, "")
            self.assertFalse(s.has_metadata())
            gate.set()
            self.assertTrue(wait_until(s.has_metadata, 15))
        stats = self.engine.request("GET", f"/t/{s._handle}/stats")
        self.assertEqual(stats["metadata_from"], "torrent", stats)
        self.assertTrue(
            wait_until(
                lambda: self.engine.request("GET", "/status")["open_handles"] == 1, 5
            )
        )
        self.assertEqual(
            [v.name for v in s.video_files()], ["Show - 01.mkv", "Show - 02.mkv"]
        )
        saved = self.cache / ".meta" / f"{key}.torrent"
        self.assertTrue(wait_until(saved.is_file, 5))
        self.assertEqual(str(lt.torrent_info(str(saved)).info_hashes().v1), key)
        self.assertEqual(s.cache_entry(), f"{key}.go")


if __name__ == "__main__":
    unittest.main()
