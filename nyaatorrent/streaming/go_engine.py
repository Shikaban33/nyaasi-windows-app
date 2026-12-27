"""Streaming through the shared Go torrent engine, run as a sidecar process.

The engine (`torrentengine.exe` from the torrent-engine package, see its
PROTOCOL.md) runs next to the app and is driven over a loopback HTTP API. It
serves each video file as an HTTP URL with Range support, so the player reads
straight from it. Downloads stay on libtorrent (backend.torrent_service); only
"Watch" uses the engine.

- EngineProcess starts the exe on first use, reads its handshake, restarts it
  if it died, and shuts it down with the app. Its stdin is a pipe, so it can't
  outlive the app even if the app is killed.
- GoStreamSession is a drop-in for engine.StreamSession (what the player,
  the server and the main window use of it).

Each torrent's data is one folder `<cache>/<infohash>.go`, its saved metadata
`<cache>/.meta/<infohash>.torrent` (the same file the libtorrent code uses).
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import queue
import select
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from urllib.parse import parse_qs, quote, urlparse

from release_picker import info_hash_of

from nyaatorrent.streaming import engine as lt_engine
from nyaatorrent.streaming.engine import (
    METADATA_DIR_NAME,
    PREBUFFER,
    READ_AHEAD,
    VIDEO_EXTENSIONS,
    StreamClosedError,
    VideoFile,
)

# Path of an engine exe to use instead of the torrent-engine package's
ENGINE_EXE_ENV = "NYAATORRENT_ENGINE_EXE"
# Set to "libtorrent" to stream with the old libtorrent engine
ENGINE_CHOICE_ENV = "NYAATORRENT_STREAM_ENGINE"
STATE_DIR = Path.home() / ".nyaatorrent_engine"  # DHT nodes, the engine's log
STARTUP_TIMEOUT = 20.0  # seconds for the handshake
RESTART_EVERY = 3.0  # seconds, at least, between starts (a crashing exe)
REQUEST_TIMEOUT = 5.0  # seconds per control request
SHUTDOWN_WAIT = 4.0  # seconds for the process to exit on shutdown
CACHE_SUFFIX = ".go"  # <infohash>.go: a torrent's folder in the cache
# Stuck streams (see GoStreamSession.check_health)
HEALTH_CHECK_EVERY = lt_engine.HEALTH_CHECK_EVERY
STALL_GRACE = lt_engine.STALL_GRACE
REANNOUNCE_EVERY = lt_engine.REANNOUNCE_EVERY
READ_POLL = 0.25  # seconds between "still wanted?" checks while a read waits
# Seconds between tries of an open while the engine is (re)starting: a start
# within RESTART_EVERY of the last one is refused, so these cover that
OPEN_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0, 4.0)
PREFETCH_PENDING = -1  # GoStreamSession._prefetches: the request is on its way

log = logging.getLogger(__name__)


class EngineError(RuntimeError):
    """A failed engine request. `status` is the HTTP status (0: no answer).
    A RuntimeError, like libtorrent's errors, so the player's handlers apply."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class EngineUnavailableError(EngineError):
    """The engine isn't running (missing exe, crashed, didn't start)."""


class EngineRestartingError(EngineUnavailableError):
    """Transient: the engine stopped and is being (or soon will be) started
    again, or a start is in progress. Worth trying again in a moment."""


# ── Finding the exe ───────────────────────────────────────────────────────────


def _package_exe() -> Path | None:
    """The exe bundled in the torrent-engine package (project-packages), or
    None if the package or its exe isn't installed. Imported lazily: the app
    streams with libtorrent without it. In the built exe, build_exe.py collects
    the package with its exe, so this works there too."""
    try:
        import torrent_engine
    except ImportError:
        return None
    try:
        return torrent_engine.exe_path()
    except FileNotFoundError:
        return None


def engine_exe() -> Path | None:
    """The engine's executable, or None if it isn't there (or turned off).
    NYAATORRENT_ENGINE_EXE picks another exe (e.g. an unreleased build)."""
    if os.environ.get(ENGINE_CHOICE_ENV, "").lower() == "libtorrent":
        return None
    if custom := os.environ.get(ENGINE_EXE_ENV):
        exe = Path(custom)
        return exe if exe.is_file() else None
    return _package_exe()


def cache_entry_name(info_hash: str) -> str:
    """A torrent's top-level name in the stream cache folder."""
    return f"{info_hash}{CACHE_SUFFIX}"


# ── The process ───────────────────────────────────────────────────────────────


class EngineProcess:
    """The engine sidecar: started on first use, restarted if it died.
    Thread-safe. `generation` goes up with every start: handles of an older
    generation are gone (see GoStreamSession._handle_now)."""

    def __init__(
        self,
        data_dir: Path,
        meta_dir: Path | None = None,
        state_dir: Path | None = None,
        exe: Path | None = None,
        extra_args: Sequence[str] = (),
        command: Sequence[str] | None = None,
    ) -> None:
        """`exe` defaults to engine_exe(); `command` replaces it (and may have
        arguments of its own, e.g. a fake engine script in the tests).
        `extra_args` go after the folders (e.g. "-bind", "127.0.0.1")."""
        self.data_dir = Path(data_dir)
        self.meta_dir = Path(meta_dir or self.data_dir / METADATA_DIR_NAME)
        self.state_dir = Path(state_dir or STATE_DIR)
        self._exe = exe
        self._extra_args = list(extra_args)
        self._command = list(command) if command else None
        # Guards the fields below; held only briefly, never across the start
        # (the handshake can take STARTUP_TIMEOUT): `_starting` marks a start
        # in progress, and `_cond` wakes those waiting for it
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._starting = False
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self._port = 0
        self._token = ""
        self.version = ""
        self.generation = 0
        self._last_start = -RESTART_EVERY
        self._closed = False
        # Cache entries of streams closed while their open (or reopen, or
        # .torrent hand-over) was still on its way: that finishes the close
        # on the engine later, and until then the engine may still have their
        # data open, so the cache trimming must leave it alone (entry -> count)
        self._closing: dict[str, int] = {}
        # Called (on the closing thread) each time such a late close is done:
        # the data it left behind can be trimmed now (MainWindow prunes)
        self.on_late_close_done: Callable[[], None] | None = None

    @property
    def exe(self) -> Path | None:
        return self._exe or engine_exe()

    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def ensure(self, start: bool = True, wait: bool = True) -> tuple[int, str]:
        """(port, token) of the running engine, starting it if needed.
        Raises EngineUnavailableError (EngineRestartingError while it's being
        started again). With start=False a stopped engine isn't started; with
        wait=False a start in progress (on another thread) isn't waited for.
        Both never block: for the GUI thread."""
        with self._cond:
            while True:
                if self._closed:
                    raise EngineUnavailableError("the torrent engine was shut down")
                if self.running():
                    return self._port, self._token
                if not self._starting:
                    break
                if not wait or not start:
                    raise EngineRestartingError("the torrent engine is starting")
                self._cond.wait()
            if not start:
                if self._proc is not None:
                    raise EngineRestartingError(
                        "the torrent engine stopped, restarting"
                    )
                raise EngineUnavailableError("the torrent engine isn't running")
            if self._proc is not None:
                log.warning("Torrent engine exited (%s)", self._proc.returncode)
                self._cleanup_locked()
            now = time.monotonic()
            if now - self._last_start < RESTART_EVERY:
                raise EngineRestartingError("the torrent engine stopped, restarting")
            self._last_start = now
            self._starting = True
        try:
            proc, log_file, port, token, version = self._launch()
        except BaseException:
            with self._cond:
                self._starting = False
                self._cond.notify_all()
            raise
        with self._cond:
            self._starting = False
            self._cond.notify_all()
            if not self._closed:
                self._proc, self._log_file = proc, log_file
                self._port, self._token, self.version = port, token, version
                self.generation += 1
                log.info("Torrent engine %s on port %d", version, port)
                return port, token
        # Shut down while it was starting
        _kill(proc)
        _close_quietly(proc.stdin, proc.stdout, log_file)
        raise EngineUnavailableError("the torrent engine was shut down")

    def _launch(self) -> tuple[subprocess.Popen, object, int, str, str]:
        """Start the process and read its handshake (blocks, without the lock).
        Returns (process, log file, port, token, version)."""
        if self._command is None:
            exe = self.exe
            if exe is None:
                raise EngineUnavailableError("the torrent engine is missing")
            command = [str(exe)]
        else:
            command = self._command
        for folder in (self.data_dir, self.meta_dir, self.state_dir):
            folder.mkdir(parents=True, exist_ok=True)
        args = [
            *command,
            "-data",
            str(self.data_dir),
            "-meta",
            str(self.meta_dir),
            "-state",
            str(self.state_dir),
            *self._extra_args,
        ]
        try:
            log_file = open(self.state_dir / "torrentengine.log", "wb")  # noqa: SIM115
        except OSError:
            log_file = None
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,  # closed (app gone): the engine exits
                stdout=subprocess.PIPE,
                stderr=log_file or subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            _close_quietly(log_file)
            raise EngineUnavailableError(
                f"the torrent engine didn't start: {exc}"
            ) from exc
        lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(
            target=_drain, args=(proc.stdout, lines), name="engine-out", daemon=True
        ).start()
        try:
            line = lines.get(timeout=STARTUP_TIMEOUT)
            hello = json.loads(line)
            port, token = int(hello["port"]), str(hello["token"])
        except (queue.Empty, ValueError, KeyError, TypeError) as exc:
            _kill(proc)
            _close_quietly(proc.stdin, proc.stdout, log_file)
            raise EngineUnavailableError(
                "the torrent engine didn't start (no handshake)"
            ) from exc
        return proc, log_file, port, token, str(hello.get("version", ""))

    def _cleanup_locked(self) -> None:
        proc, self._proc = self._proc, None
        log_file, self._log_file = self._log_file, None
        if proc is not None:
            _close_quietly(proc.stdin, proc.stdout)
        _close_quietly(log_file)

    def base_url(self, start: bool = True) -> str:
        """The engine's URL; start=False: never starts or waits (see ensure)."""
        port, token = self.ensure(start=start, wait=start)
        return f"http://127.0.0.1:{port}/{token}"

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        timeout: float = REQUEST_TIMEOUT,
        start: bool = True,
    ) -> dict:
        """A control request (`path` after the token, e.g. "/open"). Returns
        the JSON answer; raises EngineError (EngineUnavailableError when the
        engine can't be reached). With start=False a stopped engine isn't
        started for it, and a start in progress isn't waited for (closing and
        cancelling: nothing to do then; and the GUI thread never blocks on a
        start)."""
        port, token = self.ensure(start=start, wait=start)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            data = None if body is None else json.dumps(body).encode()
            headers = {"Content-Type": "application/json"} if data else {}
            conn.request(method, f"/{token}{path}", body=data, headers=headers)
            response = conn.getresponse()
            raw = response.read()
        except (OSError, http.client.HTTPException) as exc:
            if not self.running():
                raise EngineRestartingError("the torrent engine stopped") from exc
            raise EngineError(f"the torrent engine didn't answer: {exc}") from exc
        finally:
            conn.close()
        try:
            answer = json.loads(raw) if raw else {}
        except ValueError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        if response.status >= 400:
            message = answer.get("error") or f"HTTP {response.status}"
            raise EngineError(str(message), response.status)
        return answer

    def closing_cache_entries(self) -> set[str]:
        """Cache entries of streams whose close on the engine is still to come
        (see GoStreamSession.close): the cache trimming must keep them."""
        with self._lock:
            return set(self._closing)

    def _closing_begin(self, entry: str) -> None:
        with self._lock:
            self._closing[entry] = self._closing.get(entry, 0) + 1

    def _closing_end(self, entry: str) -> None:
        with self._lock:
            left = self._closing.get(entry, 0) - 1
            if left > 0:
                self._closing[entry] = left
            else:
                self._closing.pop(entry, None)
        callback = self.on_late_close_done
        if callback is not None:
            try:
                callback()
            except Exception:  # noqa: BLE001 (never break the closing thread)
                log.exception("on_late_close_done failed")

    def shutdown(self) -> None:
        """Stop the engine (it saves its state first). Safe to call again."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()  # (a start in progress is stopped by ensure)
            proc = self._proc
            port, token = self._port, self._token
        if proc is None:
            return
        if proc.poll() is None:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                conn.request("POST", f"/{token}/shutdown", body=b"{}")
                conn.getresponse().read()
                conn.close()
            except (OSError, http.client.HTTPException):
                pass
            try:
                if proc.stdin is not None:
                    proc.stdin.close()  # the other way it stops
            except OSError:
                pass
            try:
                proc.wait(SHUTDOWN_WAIT)
            except subprocess.TimeoutExpired:
                _kill(proc)
        with self._lock:
            self._cleanup_locked()


def _drain(pipe, lines: queue.Queue[bytes]) -> None:
    """Read the engine's stdout: the handshake line, then nothing (but keep
    reading, so it can never block on a full pipe)."""
    try:
        for line in iter(pipe.readline, b""):
            lines.put(line)
    except (OSError, ValueError):
        pass


def _close_quietly(*files) -> None:
    for f in files:
        try:
            if f is not None:
                f.close()
        except OSError:
            pass


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
        proc.wait(2)
    except (OSError, subprocess.TimeoutExpired):
        pass


# ── Reading a stream URL ──────────────────────────────────────────────────────


def http_range_read(
    url: str,
    offset: int,
    length: int,
    cancelled: Callable[[], bool] | None = None,
) -> bytes:
    """GET bytes [offset, offset+length) of `url`, waiting for them as long
    as `cancelled()` is False. A small client of its own: http.client can't
    be woken up to check `cancelled` while it waits for data."""
    parsed = urlparse(url)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    request = (
        f"GET {target} HTTP/1.1\r\nHost: {parsed.hostname}:{parsed.port}\r\n"
        f"Range: bytes={offset}-{offset + length - 1}\r\nConnection: close\r\n\r\n"
    ).encode()
    sock = socket.create_connection((parsed.hostname, parsed.port), REQUEST_TIMEOUT)
    try:
        sock.sendall(request)
        sock.setblocking(False)
        buffer = bytearray()
        head_end = -1
        expected: int | None = None
        while True:
            if head_end < 0:
                head_end = buffer.find(b"\r\n\r\n")
                if head_end >= 0:
                    expected = _check_head(bytes(buffer[:head_end]))
                    del buffer[: head_end + 4]
            if expected is not None and len(buffer) >= expected:
                return bytes(buffer[:expected])
            if cancelled is not None and cancelled():
                raise StreamClosedError("Request cancelled")
            readable, _, _ = select.select([sock], [], [], READ_POLL)
            if not readable:
                continue
            chunk = sock.recv(256 * 1024)
            if not chunk:  # closed (no Content-Length) or ended early
                if head_end >= 0:
                    return bytes(buffer[:length])
                raise StreamClosedError("The torrent engine ended the stream")
            buffer += chunk
    except OSError as exc:
        raise StreamClosedError(f"Stream read failed: {exc}") from exc
    finally:
        sock.close()


def _check_head(head: bytes) -> int | None:
    """The body length of a range answer; StreamClosedError if it isn't one."""
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    if status == 416:
        return 0
    if status not in (200, 206):
        raise StreamClosedError(f"The torrent engine answered {status}")
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "content-length" and value.strip().isdigit():
            return int(value.strip())
    return None


# ── A stream ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class WarmHandle:
    """An open handle handed over by the warmer (see warmup.GoWarmer)."""

    handle: int
    generation: int
    info_hash: str
    preload: int | None = None  # its background preload, cancelled on take-over


def _magnet_name(magnet: str) -> str:
    try:
        return parse_qs(urlparse(magnet).query).get("dn", [""])[0]
    except ValueError:
        return ""


def extra_trackers() -> list[str]:
    """Public trackers added to every torrent (read at call time: tests clear
    them, see helpers.seeder.make_offline)."""
    return list(lt_engine.EXTRA_TRACKERS)


def saved_torrent(meta_dir: Path, info_hash: str) -> bytes | None:
    """The saved .torrent of `info_hash`, if there is one."""
    try:
        return (meta_dir / f"{info_hash}.torrent").read_bytes()
    except OSError:
        return None


def fetch_torrent_bytes(
    url: str | None, magnet: str, cache_dir: Path, info_hash: str
) -> bytes | None:
    """The torrent file: saved metadata, else Nyaa's .torrent (saved by
    fetch_torrent for next time). None if neither is there. Blocks."""
    meta_dir = cache_dir / METADATA_DIR_NAME
    data = saved_torrent(meta_dir, info_hash)
    if data is not None or not url:
        return data
    from nyaatorrent.streaming.episodes import fetch_torrent  # (imports libtorrent)

    try:
        fetch_torrent(url, magnet, cache_dir)
    except (OSError, RuntimeError):
        return None  # peers will send the file list
    return saved_torrent(meta_dir, info_hash)


def open_torrent(engine: EngineProcess, magnet: str, torrent: bytes | None) -> dict:
    """POST /open. Returns the engine's answer (handle, info_hash, cache_entry)."""
    body: dict = {"magnet": magnet, "trackers": extra_trackers()}
    if torrent:
        body["torrent"] = base64.b64encode(torrent).decode()
    try:
        return engine.request("POST", "/open", body)
    except EngineError as exc:
        if not torrent or exc.status != 400:
            raise
        # A bad saved .torrent (not this one, damaged): open without it
        body.pop("torrent")
        return engine.request("POST", "/open", body)


def videos_of(files: list[dict]) -> list[VideoFile]:
    """The video files of an engine file list (GET /t/{h}), unordered. Paths
    use this system's separator, as libtorrent's do: the watch history saved
    from either engine names the same episode the same way."""
    return [
        VideoFile(int(f["index"]), str(PurePath(str(f["path"]))), int(f["size"]))
        for f in files
        if PurePath(str(f["path"])).suffix.lower() in VIDEO_EXTENSIONS
    ]


class GoStreamSession:
    """One torrent streamed through the Go engine. A drop-in for
    engine.StreamSession. Thread-safe.

    Opening runs in the background, so the constructor never blocks: until
    then has_metadata() is False, and a failure is in `open_error` (set only
    once retries of a transient failure, the engine restarting, ran out). It
    never waits for Nyaa's .torrent: that comes later, see _add_torrent.

    No engine request is ever made while `_lock` is held. The methods the GUI
    thread calls never start the engine or wait for its start: after a crash
    the torrent is opened again on a thread of its own (_reopen), and until
    then they raise EngineRestartingError (or report nothing). select(),
    set_duration() and prebuffer_status() make no engine request at all:
    select() records the choice and sends its requests from a thread of its
    own (wait_idle() waits for those), and prebuffer_status() returns the
    last known status (refresh_prebuffer_status() asks the engine, from the
    player's status thread)."""

    shared = False  # never a download's torrent (those stay on libtorrent)
    # select() never blocks and check_health/prefetch need no lock around
    # them against it (PlayerView's status thread: see _StatusPoller)
    background_requests = True

    def __init__(
        self,
        engine: EngineProcess,
        magnet: str,
        cache_dir: Path | None = None,
        prebuffer: int = PREBUFFER,
        read_ahead_seconds: int = 60,
        torrent_url: str | None = None,
        warm: WarmHandle | None = None,
    ) -> None:
        self._engine = engine
        self._magnet = magnet
        self._cache_dir = Path(cache_dir or engine.data_dir)
        self.info_hash = info_hash_of(magnet) or ""
        if not self.info_hash:
            raise EngineError("Not a valid magnet link")
        self._prebuffer = max(lt_engine.MB, prebuffer)
        self._read_ahead_seconds = read_ahead_seconds
        self._read_ahead = max(READ_AHEAD, 3 * self._prebuffer)
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._opened = threading.Event()
        self._handle: int | None = None
        self._generation = 0
        self._entry = cache_entry_name(self.info_hash)
        self.open_error = ""  # why opening failed ("" while fine)
        self.problem = ""
        self.file: VideoFile | None = None
        self._start_offset = 0
        self._info: dict | None = None  # GET /t/{h} once it has metadata
        # Preload ids are numbered by the engine process: after a restart the
        # new one counts from 1 again, so each id keeps the engine generation
        # it came from, and is only ever cancelled on that one
        self._preload: int | None = None  # the selected file's (urgent)
        self._preload_generation = 0
        self._preload_starting: VideoFile | None = None  # its request on its way
        # file index -> (background preload, generation); (PREFETCH_PENDING, 0)
        # while its request is on its way
        self._prefetches: dict[int, tuple[int, int]] = {}
        # prebuffer_status(): (file, engine generation, status) last asked
        self._prebuffer_known: tuple[VideoFile, int, tuple[int, int, bool]] | None = (
            None
        )
        self._refreshing = False  # a refresh_prebuffer_status is on its way
        # select() and set_duration(): requests sent from threads of their own
        self._jobs = 0
        self._jobs_done = threading.Condition()
        # close(): what it asked for, for handles that turn up after it
        self._delete_on_close = True
        # close() came while an open, a reopen or the .torrent hand-over was
        # on its way: the engine-side close comes later (_end_late_close)
        self._late_close = False
        # _add_torrent's extra handle is open: close() leaves our own handle's
        # close (the one that may delete) to it, see _add_torrent
        self._extra_open = False
        self._deferred_close: tuple[int, bool] | None = None
        # _reopen after an engine restart: one at a time; set when none runs
        self._reopen_done = threading.Event()
        self._reopen_done.set()
        # check_health
        self._next_health_check = 0.0
        self._stalled_since: float | None = None
        self._last_downloaded = -1
        self._last_reannounce = 0.0
        if warm is not None and warm.generation == engine.generation:
            self._adopt(warm)
        else:
            threading.Thread(
                target=self._open,
                args=(torrent_url,),
                name="go-stream-open",
                daemon=True,
            ).start()

    # ── Opening ───────────────────────────────────────────────────────────────

    def _adopt(self, warm: WarmHandle) -> None:
        """Take over a warm handle instead of opening the torrent again (the
        warmer's preload is cancelled in the background: the constructor runs
        on the GUI thread)."""
        with self._lock:
            self._handle, self._generation = warm.handle, warm.generation
        self._opened.set()
        if warm.preload is not None:
            self._in_background(
                "go-stream-adopt", self._cancel_preload, warm.preload, warm.generation
            )

    def _open(self, torrent_url: str | None) -> None:
        """Open the torrent at once: with its saved .torrent if there is one,
        else with the magnet only. Nyaa's .torrent is fetched after that, on
        this thread, and handed over when it comes (_add_torrent)."""
        torrent = saved_torrent(self._cache_dir / METADATA_DIR_NAME, self.info_hash)
        try:
            opened = self._open_handle(torrent)
        finally:
            self._opened.set()  # (after a late close: nothing is left open then)
            self._end_late_close()
        if opened and torrent is None and torrent_url:
            self._add_torrent(torrent_url)

    def _open_handle(self, torrent: bytes | None) -> bool:
        """_open's request. True when the torrent is open (and still wanted)."""
        try:
            answer = self._open_retrying(torrent)
            handle, generation = int(answer["handle"]), self._engine.generation
        except StreamClosedError:
            return False  # closed meanwhile: nothing was opened
        except (EngineError, KeyError, TypeError, ValueError) as exc:
            self.open_error = str(exc) or "the torrent engine failed"
            log.warning("Couldn't open %s: %s", self.info_hash, self.open_error)
            return False
        # The request ran without the lock: close() may have come meanwhile.
        # It found no handle then, so this one is closed here, as it asked.
        with self._lock:
            closed = self._closed.is_set()
            if not closed:
                self._handle, self._generation = handle, generation
                if answer.get("cache_entry"):
                    self._entry = str(answer["cache_entry"])
            delete = self._delete_on_close
        if closed:
            self._close_handle(handle, delete)
            return False
        return True

    def _open_retrying(self, torrent: bytes | None) -> dict:
        """POST /open, tried again a few times while the engine is (re)starting.
        Raises StreamClosedError when closed meanwhile."""
        for delay in (*OPEN_RETRY_DELAYS, None):
            if self._closed.is_set():
                raise StreamClosedError("Stream closed")
            try:
                return open_torrent(self._engine, self._magnet, torrent)
            except EngineRestartingError as exc:
                if delay is None:
                    raise
                log.info("Opening %s again soon: %s", self.info_hash, exc)
            if self._closed.wait(delay):
                raise StreamClosedError("Stream closed")
        raise AssertionError("unreachable")

    def _add_torrent(self, torrent_url: str) -> None:
        """Fetch Nyaa's .torrent (blocks) and give it to the open torrent: the
        engine installs the file list of a second open on the torrent already
        running, so it doesn't have to come from peers. Opens are counted, so
        the extra handle is closed again at once; the torrent stays open on
        ours. fetch_torrent also saves it, for _reopen."""
        data = fetch_torrent_bytes(
            torrent_url, self._magnet, self._cache_dir, self.info_hash
        )
        if data is None:
            return  # peers will send the file list
        # The engine deletes the data only on the close of the LAST handle. So
        # while the extra handle is open, close() doesn't close ours: it leaves
        # that close (with its delete) to us, after the extra one is closed.
        with self._lock:
            if (
                self._closed.is_set()
                or self._handle is None
                or self._generation != self._engine.generation
            ):
                return  # (a reopen after a restart uses the saved .torrent)
            self._extra_open = True
        try:
            try:
                answer = open_torrent(self._engine, self._magnet, data)
                extra = int(answer["handle"])
            except (EngineError, KeyError, TypeError, ValueError) as exc:
                log.info("Couldn't add the .torrent of %s: %s", self.info_hash, exc)
            else:
                self._close_handle(extra, delete=False)
        finally:
            with self._lock:
                deferred, self._deferred_close = self._deferred_close, None
                if deferred is None:
                    self._extra_open = False
            if deferred is not None:
                # (close() came: _extra_open stays set until this is done, so
                # _end_late_close doesn't end the late close before it)
                self._close_handle(*deferred)
                with self._lock:
                    self._extra_open = False
            self._end_late_close()

    def _handle_now(self, wait: bool = False) -> int:
        """The handle. If the engine restarted since (its handles are gone),
        the torrent is opened again by _reopen, on a thread of its own: this
        waits for that with wait=True (worker threads), else (the GUI thread,
        status calls) raises EngineRestartingError meanwhile."""
        with self._lock:
            if self._closed.is_set():
                raise StreamClosedError("Stream closed")
            if self._handle is None:
                raise EngineError(self.open_error or "the torrent isn't open yet")
            if self._generation == self._engine.generation and self._engine.running():
                return self._handle
            start = self._reopen_done.is_set()
            if start:
                self._reopen_done.clear()
        if start:
            threading.Thread(
                target=self._reopen, name="go-stream-reopen", daemon=True
            ).start()
        if not wait:
            raise EngineRestartingError("the torrent engine is restarting")
        deadline = time.monotonic() + STARTUP_TIMEOUT + 2 * REQUEST_TIMEOUT
        while not self._reopen_done.wait(READ_POLL):
            if self._closed.is_set():
                raise StreamClosedError("Stream closed")
            if time.monotonic() > deadline:
                raise EngineRestartingError("the torrent engine is restarting")
        with self._lock:
            if self._closed.is_set():
                raise StreamClosedError("Stream closed")
            if self._generation == self._engine.generation and self._engine.running():
                return self._handle
        raise EngineRestartingError("the torrent engine is restarting")

    def _reopen(self) -> None:
        """Open the torrent again on a restarted engine (its handles are gone)
        and set the selected file up again. Never under the lock."""
        try:
            for delay in (*OPEN_RETRY_DELAYS, None):
                if self._closed.is_set():
                    return
                try:
                    self._engine.ensure()  # (blocks for a start: fine here)
                    break
                except EngineRestartingError:
                    if delay is None or self._closed.wait(delay):
                        return
            with self._lock:
                if self._generation == self._engine.generation:
                    return  # (nothing to do after all)
            torrent = saved_torrent(self._engine.meta_dir, self.info_hash)
            answer = open_torrent(self._engine, self._magnet, torrent)
            handle, generation = int(answer["handle"]), self._engine.generation
            with self._lock:
                closed = self._closed.is_set()
                if not closed:
                    self._handle, self._generation = handle, generation
                    self._preload = None
                    self._prefetches = {}
                delete = self._delete_on_close
                video = self.file
            if closed:
                self._close_handle(handle, delete)
                return
            if video is not None:
                self._start_preload(video)
                self._send_read_ahead()
        except (EngineError, StreamClosedError, KeyError, TypeError, ValueError) as exc:
            log.info("Couldn't open %s again: %s", self.info_hash, exc)
        finally:
            self._reopen_done.set()
            self._end_late_close()

    def _call(
        self, method: str, path: str, body: dict | None = None, wait: bool = False
    ) -> dict:
        """A request about this torrent: `path` has "{h}" for the handle. It
        never starts the engine itself; wait: see _handle_now."""
        handle = self._handle_now(wait)
        try:
            return self._engine.request(
                method, path.format(h=handle), body, start=False
            )
        except EngineError as exc:
            if exc.status != 404 or self._engine.generation == self._generation:
                raise
        # Restarted in between: once more with the new handle
        handle = self._handle_now(wait)
        return self._engine.request(method, path.format(h=handle), body, start=False)

    # ── Metadata and file selection ───────────────────────────────────────────

    def has_metadata(self) -> bool:
        if self._info is not None:
            return True
        if not self._opened.is_set() or self._handle is None:
            return False
        try:
            info = self._call("GET", "/t/{h}")
        except (EngineError, StreamClosedError):
            return False
        if info.get("has_metadata") and info.get("files"):
            self._info = info
            return True
        return False

    def name(self) -> str:
        if self._info is not None and self._info.get("name"):
            return str(self._info["name"])
        return _magnet_name(self._magnet) or "Unknown"

    def video_files(self) -> list[VideoFile]:
        """Video files in watching order. Requires metadata."""
        from nyaatorrent.streaming.episodes import order_episodes  # (imports this)

        if not self.has_metadata():
            raise EngineError("The torrent's metadata isn't here yet")
        return order_episodes(videos_of(self._info["files"]))

    def select(self, video: VideoFile, start_fraction: float = 0.0) -> None:
        """Start streaming `video` (or switch to it): its start (and the
        resume point) are fetched first (an urgent preload; the end, where
        players read the index, is fetched when the player reads it). Never blocks
        (the GUI thread calls it): the choice is recorded at once, and the
        engine requests (cancelling the old preloads, the new preload, the
        read-ahead) are sent from a thread of their own."""
        # Back off a little: the resume estimate (time / duration) is rough
        estimate = int(video.size * min(max(start_fraction, 0.0), 1.0))
        with self._lock:
            old = (self._preload, self._preload_generation)
            self._preload = None
            prefetches = list(self._prefetches.values())
            self._prefetches = {}
            self.file = video
            self._start_offset = max(0, estimate - self._prebuffer // 2)
            self._stalled_since = None
            self._last_downloaded = -1
            self._prebuffer_known = None
        cancels = [
            (preload, generation)
            for preload, generation in [old, *prefetches]
            if preload is not None and preload >= 0
        ]
        self._in_background("go-stream-select", self._set_up, video, cancels)

    def _set_up(self, video: VideoFile, cancels: list[tuple[int, int]]) -> None:
        """select()'s requests (on a thread of its own)."""
        for preload, generation in cancels:
            self._cancel_preload(preload, generation)
        if self.file is not video:
            return  # switched again meanwhile: that select sets its file up
        try:
            self._start_preload(video)
            self._send_read_ahead()
        except EngineError as exc:
            self.problem = str(exc)  # prebuffer_status tries again (restarts)
        except StreamClosedError:
            pass

    def _in_background(self, name: str, job: Callable, *args) -> None:
        """Run `job(*args)` on a thread of its own (engine requests the GUI
        thread must not wait for). wait_idle() waits for it."""

        def run() -> None:
            try:
                job(*args)
            except Exception:  # noqa: BLE001 (a thread of its own: log it)
                log.exception("%s failed", name)
            finally:
                with self._jobs_done:
                    self._jobs -= 1
                    self._jobs_done.notify_all()

        with self._jobs_done:
            self._jobs += 1
        threading.Thread(target=run, name=name, daemon=True).start()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Wait for the requests select() and set_duration() sent in the
        background (tests and tools). False if they took longer."""
        with self._jobs_done:
            return self._jobs_done.wait_for(lambda: self._jobs == 0, timeout)

    def _start_preload(self, video: VideoFile) -> None:
        """The urgent preload of `video`, unless it has one (or one is on its
        way). The request runs without the lock; a preload that comes back
        for a file no longer selected is cancelled. One that came from
        another engine generation than asked for (a restart in between) is
        neither kept nor cancelled: its id may be someone else's there."""
        with self._lock:
            if self.file is not video or self._preload_starting is video:
                return
            if self._preload is not None:
                return
            self._preload_starting = video
            body = {
                "file": video.index,
                "head": self._prebuffer,
                # Head only, like TorrServer: the engine is reader-driven, so
                # an index at the end (MKV cues, MP4 moov) is fetched when the
                # player reads it.
                "tail": 0,
                "resume_at": self._start_offset,
                "resume_bytes": self._prebuffer if self._start_offset else 0,
                "background": False,
            }
        generation = self._engine.generation
        preload = None
        try:
            answer = self._call("POST", "/t/{h}/preload", body)
            preload = int(answer["preload"])
        finally:
            with self._lock:
                if self._preload_starting is video:
                    self._preload_starting = None
                wanted = (
                    preload is not None
                    and generation == self._engine.generation
                    and self.file is video
                    and self._preload is None
                    and not self._closed.is_set()
                )
                if wanted:
                    self._preload, self._preload_generation = preload, generation
        if preload is not None and not wanted:
            self._cancel_preload(preload, generation)

    def _cancel_preload(self, preload: int, generation: int) -> None:
        """Cancel `preload`, made on engine generation `generation`: never on
        another one (ids start at 1 again on a restarted engine)."""
        if generation != self._engine.generation:
            return  # gone with the engine it was made on
        try:
            self._engine.request("POST", f"/p/{preload}/cancel", {}, start=False)
        except EngineError:
            pass  # gone already (restarted, or closed with its handle)

    def prebuffer_status(self) -> tuple[int, int, bool]:
        """(bytes downloaded, bytes needed, ready) of what the player needs
        before it can start: the selected file's start (the buffer size) and,
        when resuming, as much again from the resume point.
        Never makes an engine request (the GUI thread calls it): the last
        known status, refreshed by refresh_prebuffer_status() (the player's
        status thread), or else by a refresh started here in the background.
        Reports nothing for a file just selected, or after a restart until
        _reopen has set the file up again."""
        if self.file is None or self._closed.is_set():
            return 0, 0, False
        with self._lock:
            start = not self._refreshing
            if start:
                self._refreshing = True
        if start:
            threading.Thread(
                target=self._refresh_claimed, name="go-stream-prebuffer", daemon=True
            ).start()
        return self._known_status()

    def refresh_prebuffer_status(self) -> tuple[int, int, bool]:
        """Ask the engine for prebuffer_status() (blocks up to REQUEST_TIMEOUT:
        never on the GUI thread) and return it. While another refresh is on
        its way, returns the last known status instead of asking again."""
        with self._lock:
            busy = self._refreshing
            self._refreshing = True
        if not busy:
            self._refresh_claimed()
        return self._known_status()

    def _known_status(self) -> tuple[int, int, bool]:
        """The last status asked, if it's about the selected file on this
        engine process."""
        video = self.file
        known = self._prebuffer_known
        if (
            video is None
            or self._closed.is_set()
            or known is None
            or known[0] is not video
            or known[1] != self._engine.generation
        ):
            return 0, 0, False
        return known[2]

    def _refresh_claimed(self) -> None:
        """The refresh, `_refreshing` already set by the caller."""
        try:
            video = self.file
            generation = self._engine.generation
            status = self._ask_prebuffer_status(video)
            if status is not None:
                with self._lock:
                    if self.file is video and generation == self._engine.generation:
                        self._prebuffer_known = (video, generation, status)
        except Exception:  # noqa: BLE001 (a thread of its own: log it)
            log.exception("prebuffer status failed")
        finally:
            with self._lock:
                self._refreshing = False

    def _ask_prebuffer_status(
        self, video: VideoFile | None
    ) -> tuple[int, int, bool] | None:
        """The engine's prebuffer status of `video` (None: not known now)."""
        if video is None or self._closed.is_set():
            return None
        try:
            self._handle_now()  # (after a restart: opens it again, in the background)
            if self._preload is None:
                self._start_preload(video)  # (it failed before)
        except (EngineError, StreamClosedError, KeyError, TypeError, ValueError):
            return None
        with self._lock:
            preload, generation = self._preload, self._preload_generation
        if preload is None or generation != self._engine.generation:
            return None
        try:
            status = self._engine.request("GET", f"/p/{preload}", start=False)
        except EngineError as exc:
            if exc.status == 404:
                with self._lock:
                    if self._preload == preload:
                        self._preload = None  # forgotten (restarted): start it again
            return None
        if self.file is not video:  # select() ran meanwhile: out of date
            return None
        total, done = int(status.get("total", 0)), int(status.get("done", 0))
        ready = bool(status.get("finished")) or (total > 0 and done >= total)
        return min(done, total), total, ready

    def prefetch(self, video: VideoFile) -> None:
        """Preload what `video` (the next episode) needs before it can play,
        below everything the player reads. Once per file. Blocks on the
        engine: the player's status thread calls it."""
        if self._closed.is_set() or self.file is None or video.index == self.file.index:
            return
        with self._lock:
            if video.index in self._prefetches:
                return
            self._prefetches[video.index] = (PREFETCH_PENDING, 0)
            prefetches = self._prefetches
        body = {
            "file": video.index,
            "head": self._prebuffer,
            "tail": 0,  # head only: the end is read on demand when it plays
            "resume_at": 0,
            "resume_bytes": 0,
            "background": True,
        }
        generation = self._engine.generation
        preload = None
        try:
            preload = int(self._call("POST", "/t/{h}/preload", body)["preload"])
        except (EngineError, StreamClosedError, KeyError, TypeError, ValueError):
            pass  # tried again on the next call
        with self._lock:
            # select() or a reopen cleared the list meanwhile: not wanted now
            pending = prefetches.get(video.index, (None, 0))[0] == PREFETCH_PENDING
            wanted = (
                preload is not None
                and generation == self._engine.generation
                and self._prefetches is prefetches
                and pending
                and not self._closed.is_set()
            )
            if wanted:
                prefetches[video.index] = (preload, generation)
            elif pending:
                del prefetches[video.index]
        if preload is not None and not wanted:
            self._cancel_preload(preload, generation)

    def set_duration(self, duration_ms: int) -> None:
        """Turn the read-ahead time into bytes using the episode's bitrate
        (sent to the engine in the background: the GUI thread calls this)."""
        video = self.file
        if video is None or duration_ms <= 0:
            return
        bytes_per_second = video.size / (duration_ms / 1000)
        self._read_ahead = max(
            READ_AHEAD,
            3 * self._prebuffer,
            int(bytes_per_second * self._read_ahead_seconds),
        )
        self._in_background("go-stream-readahead", self._send_read_ahead_quietly)

    def _send_read_ahead_quietly(self) -> None:
        try:
            self._send_read_ahead()
        except (EngineError, StreamClosedError):
            pass  # sent again when the handle is opened again

    def _send_read_ahead(self) -> None:
        self._call("POST", "/t/{h}/readahead", {"bytes": self._read_ahead})

    # ── Reading ───────────────────────────────────────────────────────────────

    def stream_url(self, client: str | None = None) -> str:
        """The current file's URL on the engine (players read it directly).
        `client` (e.g. "player", "external") is sent as ?client=: a newer
        request ends an older one only among requests with the same client,
        so two players can read the same file at once.

        Never starts the engine or waits for it (PlayerView calls this on the
        GUI thread): while it restarts this raises EngineRestartingError and
        opens the torrent again in the background; the player asks again."""
        return self._stream_url(client, wait=False)

    def _stream_url(self, client: str | None, wait: bool) -> str:
        video = self.file
        if video is None:
            raise StreamClosedError("No file selected")
        handle = self._handle_now(wait)
        base = self._engine.base_url(start=False)
        url = f"{base}/stream/{handle}/{video.index}/{quote(video.name)}"
        if client:
            url += f"?client={quote(client, safe='')}"
        return url

    def read(
        self,
        offset: int,
        length: int,
        cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        """Up to `length` bytes at `offset`, waiting for them to download.
        Raises StreamClosedError once closed, switched or `cancelled()`.
        Runs on worker threads: waits for a reopen after an engine restart.
        Each thread reads as a client of its own (?client=read-<thread>): a
        newer request ends an older one of the same client, so two threads
        reading the same file at once must not share one."""
        video = self.file
        if video is None:
            raise StreamClosedError("No file selected")
        length = min(length, video.size - offset)
        if length <= 0:
            return b""
        try:
            url = self._stream_url(f"read-{threading.get_ident()}", wait=True)
        except EngineError as exc:
            raise StreamClosedError(str(exc)) from exc

        def stop() -> bool:
            return (
                self._closed.is_set()
                or self.file is not video
                or (cancelled is not None and cancelled())
            )

        return http_range_read(url, offset, length, stop)

    # ── Stuck streams ─────────────────────────────────────────────────────────

    def check_health(self) -> str:
        """Why the stream gets no data ("" when it's fine); looks for peers
        again when none sent anything for a while. Cheap: call it often."""
        now = time.monotonic()
        if self._closed.is_set() or self.file is None or now < self._next_health_check:
            return self.problem
        self._next_health_check = now + HEALTH_CHECK_EVERY
        try:
            self.problem = self._check_health(now)
        except EngineUnavailableError as exc:
            self.problem = str(exc)
        except EngineError as exc:
            self.problem = f"torrent engine problem: {exc}"
        except StreamClosedError:
            self.problem = ""
        return self.problem

    def _check_health(self, now: float) -> str:
        video = self.file
        st = self._call("GET", f"/t/{{h}}/stats?file={video.index}")
        if int(st.get("file_bytes_completed", 0)) >= video.size:
            self._stalled_since = None
            return ""  # the whole episode is here: nothing left to get stuck on
        if st.get("waiting_for_network"):
            self._stalled_since = None
            problem = st.get("problem") or ""
            return f"waiting for the network{': ' + problem if problem else ''}"
        if st.get("problem"):
            return f"torrent engine problem: {st['problem']}"
        peers = int(st.get("peers", 0))
        downloaded = int(st.get("bytes_completed", 0))
        if peers and downloaded != self._last_downloaded:
            self._last_downloaded = downloaded
            self._stalled_since = None
            return ""
        self._last_downloaded = downloaded
        if self._stalled_since is None:
            self._stalled_since = now
        if now - self._stalled_since < STALL_GRACE:
            return "" if peers else "no peers yet"
        if now - self._last_reannounce >= REANNOUNCE_EVERY:
            log.warning("Stream %s gets no data, looking for peers again", self.name())
            self._last_reannounce = now
            self._call("POST", "/t/{h}/reannounce", {})
        if peers:
            return "peers send no data, looking for more"
        return "no peers, looking for more"

    # ── Status and shutdown ───────────────────────────────────────────────────

    def stats(self) -> dict[str, float]:
        video = self.file
        empty = {"speed_mb": 0.0, "peers": 0, "seeds": 0, "downloaded_pct": 0.0}
        if self._closed.is_set() or self._handle is None:
            return empty
        query = f"?file={video.index}" if video is not None else ""
        try:
            st = self._call("GET", "/t/{h}/stats" + query)
        except (EngineError, StreamClosedError):
            return empty
        downloaded = 0.0
        if video is not None:
            done = int(st.get("file_bytes_completed", 0))
            downloaded = min(100.0, done / max(1, video.size) * 100)
        return {
            "speed_mb": int(st.get("download_bps", 0)) / 1024 / 1024,
            "peers": int(st.get("peers", 0)),
            "seeds": int(st.get("seeds", 0)),
            "downloaded_pct": downloaded,
        }

    def cache_entry(self) -> str:
        """The torrent's top-level name in the stream cache folder."""
        return self._entry

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self, delete_files: bool = True) -> None:
        """Stop streaming and (by default) delete the downloaded data. The
        engine deletes it once no other handle (a warm one) has it open.
        Never waits for an open, a reopen or a .torrent hand-over on its way
        (GUI thread): it marks the session closed, and whichever of those
        finishes later closes what it opened, with `delete_files`. Until then
        the cache entry stays in the engine's closing_cache_entries(), so the
        cache trimming leaves the data the engine still has open alone."""
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._delete_on_close = delete_files
            handle, generation = self._handle, self._generation
            current = handle is not None and generation == self._engine.generation
            if current and self._extra_open:
                # Ours must be the last close, so the engine deletes the data:
                # _add_torrent closes it once its extra handle is closed
                self._deferred_close = (handle, delete_files)
                late = True
            else:
                late = (handle is None and not self._opened.is_set()) or (
                    handle is not None
                    and not current
                    and not self._reopen_done.is_set()
                )
            if late:
                self._late_close = True
                self._engine._closing_begin(self._entry)
        if current and not late:
            self._close_handle(handle, delete_files)

    def _end_late_close(self) -> None:
        """A late close (see close) is done once nothing that may still open
        or close a handle is on its way: the cache entry is released then.
        Called by each of those when it finishes."""
        with self._lock:
            if (
                not self._late_close
                or not self._opened.is_set()
                or self._extra_open
                or not self._reopen_done.is_set()
            ):
                return
            self._late_close = False
            entry = self._entry
        self._engine._closing_end(entry)

    def _close_handle(self, handle: int | None, delete: bool) -> None:
        if handle is None:
            return
        try:
            self._engine.request(
                "POST", f"/t/{handle}/close", {"delete": delete}, start=False
            )
        except EngineError:
            pass  # the engine is gone: so is the handle
