"""Get torrents ready to play before Watch is pressed.

GoWarmer does it on the Go torrent engine (go_engine), which streams;
TorrentWarmer on libtorrent, for when the engine isn't there.

When a result's details or episode list are opened, its torrent is added in
the background: the file list comes from Nyaa's .torrent, peers get connected,
and the first few MB of the episode you'd watch are fetched at low priority
(on libtorrent its end too, where players read the index; the Go engine
fetches that when the player reads it). Pressing Watch then takes over
that torrent (see StreamSession's `handle`) and starts almost at once.

At most a few torrents are kept warm, each for a few minutes. Their data
stays in the stream cache folder and is trimmed with it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePath

import libtorrent as lt

from nyaatorrent.streaming.cache import part_file_name
from nyaatorrent.streaming.engine import (
    TAIL_SIZE,
    VideoFile,
    note_removed,
    piece_range,
    stream_params,
    video_files_of,
    wait_until_removed,
)
from nyaatorrent.streaming.episodes import (
    fetch_torrent,
    info_hash,
    order_episodes,
    save_metadata,
)
from nyaatorrent.streaming.go_engine import (
    EngineError,
    EngineProcess,
    WarmHandle,
    cache_entry_name,
    fetch_torrent_bytes,
    open_torrent,
    videos_of,
)

MAX_WARM = 3  # torrents kept ready at once (the least recently opened is dropped)
IDLE_SECONDS = 5 * 60  # dropped when not watched within this time
WARM_PIECE_PRIORITY = 1  # lowest: never competes with real downloads/streams
# Peer connections per warm torrent (the session allows 200 in all): enough to
# fetch a few MB at once, while leaving most to what's playing or downloading.
# A taken torrent gets the default (no limit of its own) back.
WARM_MAX_CONNECTIONS = 40


@dataclass
class _Warm:
    handle: lt.torrent_handle
    magnet: str
    touched: float
    episode_hint: str | None
    start_fraction: float
    primed: bool = False


class TorrentWarmer:
    """Thread-safe. warm() and take() are called from the GUI thread, and
    maintain() regularly (a timer) to prime new torrents and drop old ones."""

    def __init__(
        self,
        session: lt.session,
        save_dir: Path,
        prebuffer: Callable[[], int],
        enabled: Callable[[], bool],
    ) -> None:
        self._session = session
        self._save_dir = save_dir
        self._prebuffer = prebuffer
        self._enabled = enabled
        self._pool: dict[str, _Warm] = {}
        # Being added (info hash -> the cache entries it will use, so the
        # cache trimming leaves them alone meanwhile)
        self._pending: dict[str, set[str]] = {}
        # Taken by a stream while still being added: don't add it after all
        self._taken: set[str] = set()
        self._lock = threading.Lock()
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="warmup")

    def warm(
        self,
        magnet: str,
        url: str | None,
        episode_hint: str | None = None,
        start_fraction: float = 0.0,
    ) -> None:
        """Start getting `magnet` ready (no-op when off or already warm).
        `episode_hint` is the episode (path or file name) you'd most likely
        watch, `start_fraction` (0-1) roughly where you'd resume it."""
        key = info_hash(magnet)
        if not key or not self._enabled():
            return
        drop = None
        with self._lock:
            if self._closed or key in self._pending:
                return
            warm = self._pool.get(key)
            if warm is not None:
                if warm.handle.is_valid():
                    warm.touched = time.monotonic()
                    return
                drop = self._retire(key)  # removed behind our back: add it again
            self._pending[key] = {f".{key}.parts", *_magnet_name(magnet)}
        if drop is not None:
            self._remove(drop)
        self._executor.submit(self._add, key, magnet, url, episode_hint, start_fraction)

    def take(self, magnet: str) -> lt.torrent_handle | None:
        """Hand over `magnet`'s warm torrent (to stream it), if there is one."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._pool.pop(key, None)
            if key in self._pending:
                self._taken.add(key)
        if warm is None:
            return None
        try:
            if warm.handle.is_valid():
                warm.handle.set_max_connections(-1)  # a stream's own: no limit
                return warm.handle
        except RuntimeError:
            pass
        return None

    def discard(self, magnet: str) -> None:
        """Drop `magnet`'s warm torrent (e.g. it is about to be downloaded)."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._retire(key)
            if key in self._pending:
                self._taken.add(key)  # still being added: don't add it after all
        if warm is not None:
            self._remove(warm)

    def maintain(self) -> None:
        """Prime torrents whose file list just arrived; drop idle, broken and
        (when turned off) all of them."""
        now = time.monotonic()
        drop = []
        with self._lock:
            enabled = self._enabled()
            for key, warm in list(self._pool.items()):
                if not enabled or now - warm.touched > IDLE_SECONDS:
                    drop.append(self._retire(key))
                    continue
                try:
                    st = warm.handle.status()
                except RuntimeError:  # removed behind our back
                    self._pool.pop(key)
                    continue
                if st.errc.value():
                    drop.append(self._retire(key))  # a stream adds it afresh
                elif not warm.primed and st.has_metadata:
                    warm.primed = True
                    self._executor.submit(self._prime, key, warm)
        for warm in drop:
            self._remove(warm)

    def cache_entries(self) -> set[str]:
        """Top-level names in the stream cache folder in use by warm torrents
        (and ones being added): their folder (or file) and their part file
        (the cache trimming must leave them alone)."""
        with self._lock:
            handles = [w.handle for w in self._pool.values()]
            names = set().union(*self._pending.values())
        for handle in handles:
            try:
                if not handle.is_valid():
                    continue
                names.add(part_file_name(handle))
                if name := handle.status().name:
                    names.add(name)
            except RuntimeError:
                pass
        return names

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pool = [self._retire(key) for key in list(self._pool)]
        self._executor.shutdown(wait=False, cancel_futures=True)
        for warm in pool:
            self._remove(warm)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _add(
        self,
        key: str,
        magnet: str,
        url: str | None,
        hint: str | None,
        fraction: float,
        info: lt.torrent_info | None = None,
        peers: Iterable[tuple[str, int]] = (),
        touched: float | None = None,
    ) -> None:
        """Add `key` (marked pending by the caller) to the session and pool."""
        drop: list[_Warm] = []
        try:
            wait_until_removed(key)  # a stream of it was just stopped
            if self._session.find_torrent(lt.sha1_hash(bytes.fromhex(key))).is_valid():
                return  # already downloading or streaming
            params = stream_params(magnet, str(self._save_dir))
            if params.ti is None and info is not None:
                params.ti = info
            if url and params.ti is None:
                try:
                    fetched = fetch_torrent(url, magnet, self._save_dir)
                    if str(fetched.info_hashes().v1) == key:
                        params.ti = fetched
                except OSError:
                    pass  # peers will send the file list
            primed = params.ti is not None
            if params.ti is not None:
                # File list known: add it already primed (see _plan)
                plan = self._plan(params.ti, hint, fraction)
                if plan is not None:
                    params.file_priorities, params.piece_priorities = plan
            params.max_connections = WARM_MAX_CONNECTIONS
            # Never share a torrent added meanwhile (a stream or a download):
            # libtorrent 2 would hand back its handle, and dropping the warm
            # torrent later would remove it from under them
            params.flags |= lt.torrent_flags.duplicate_is_error
            params.peers = list(params.peers) + list(peers)  # (magnet x.pe too)
            with self._lock:
                if self._closed or key in self._taken:
                    return
                if params.ti is not None and key in self._pending:
                    self._pending[key] |= _entries_of(params.ti)
                try:
                    handle = self._session.add_torrent(params)
                except RuntimeError:
                    return  # added meanwhile (a download or a stream)
                now = time.monotonic()
                self._pool[key] = _Warm(
                    handle, magnet, touched or now, hint, fraction, primed
                )
                while len(self._pool) > MAX_WARM:
                    oldest = min(self._pool, key=lambda k: self._pool[k].touched)
                    drop.append(self._retire(oldest))
        finally:
            with self._lock:
                self._pending.pop(key, None)
                self._taken.discard(key)
            for warm in drop:
                self._remove(warm)

    def _plan(
        self, info: lt.torrent_info, hint: str | None, fraction: float = 0.0
    ) -> tuple[list[int], list[int]] | None:
        """(file priorities, piece priorities) that fetch the start (or the
        resume point) and the end of the episode you'd most likely watch;
        None if there's no video.

        The files those pieces touch get the lowest priority, not 0, and every
        other piece 0, so nothing more is downloaded. Not 0: libtorrent keeps
        what it gets of files at priority 0 in its ".parts" file and copies it
        out when the file is chosen, and that copy fails on a piece still
        half-downloaded ("file too short"), which pauses the torrent and drops
        every peer. Picking the warm episode would do exactly that. They must
        be applied as the torrent is added (see _prime for why).
        """
        videos = video_files_of(info)
        if not videos:
            return None
        # The player starts at its first video when there's no hint
        video = next((v for v in videos if hint and v.path == hint), None) or next(
            (v for v in videos if PurePath(v.path).name == hint), videos[0]
        )
        prebuffer = self._prebuffer()
        # Where the player starts (see StreamSession.select)
        start = max(0, int(video.size * min(max(fraction, 0.0), 1.0)) - prebuffer // 2)
        pieces = set(piece_range(info, video, start, prebuffer))
        pieces |= set(
            piece_range(info, video, max(0, video.size - TAIL_SIZE), TAIL_SIZE)
        )
        files = info.files()
        file_priorities = [0] * files.num_files()
        piece_priorities = [0] * info.num_pieces()
        for piece in pieces:
            piece_priorities[piece] = WARM_PIECE_PRIORITY
            # A piece can hold the end of one episode and the start of the next
            for part in info.map_block(piece, 0, info.piece_size(piece)):
                if not files.file_flags(part.file_index) & files.flag_pad_file:
                    file_priorities[part.file_index] = WARM_PIECE_PRIORITY
        return file_priorities, piece_priorities

    def _prime(self, key: str, warm: _Warm) -> None:
        """Prime a torrent added from a magnet, once peers sent its file list
        (torrents added with the file list are primed as added, see _plan).

        It is added again, primed, rather than changing its priorities: those
        apply in two steps (files, then libtorrent resets every piece from
        them), and in between, pieces the episodes share with their unwanted
        neighbours get downloaded, into the ".parts" file. Nothing has been
        downloaded yet (no file is wanted), and the peers are kept."""
        try:
            info = lt.torrent_info(warm.handle.torrent_file())
            peers = [p.ip for p in warm.handle.get_peer_info()]
        except RuntimeError:
            return  # removed meanwhile
        save_metadata(self._save_dir, info)  # streams of it start at once too
        if self._plan(info, warm.episode_hint, warm.start_fraction) is None:
            return  # no video: nothing to fetch, keep it connected as it is
        with self._lock:
            if self._closed or self._pool.get(key) is not warm or key in self._pending:
                return  # taken, dropped or closed meanwhile
            self._retire(key)
            self._pending[key] = _entries_of(info) | {f".{key}.parts"}
        self._remove(warm)
        self._add(
            key,
            warm.magnet,
            None,
            warm.episode_hint,
            warm.start_fraction,
            info=info,
            peers=peers,
            touched=warm.touched,
        )

    def _retire(self, key: str) -> _Warm | None:
        """Take `key` out of the pool before removing it (lock held). Noted as
        being removed right away, so a stream or download of it started
        before the removal is done waits for it (see wait_until_removed)."""
        warm = self._pool.pop(key, None)
        if warm is not None:
            note_removed(key, warm.handle)
        return warm

    def _remove(self, warm: _Warm) -> None:
        # The few MB fetched stay in the stream cache folder, trimmed with it
        try:
            self._session.remove_torrent(warm.handle)
        except RuntimeError:
            pass


def _magnet_name(magnet: str) -> set[str]:
    """The name in a magnet link ("dn"): usually the torrent's folder name."""
    try:
        name = lt.parse_magnet_uri(magnet).name
    except RuntimeError:
        return set()
    return {name} if name else set()


def _entries_of(info: lt.torrent_info) -> set[str]:
    """Cache entries a torrent uses: its folder (or file) and its part file."""
    return {info.name(), f".{info.info_hashes().get_best()}.parts"}


def pick_video(videos: list[VideoFile], hint: str | None) -> VideoFile | None:
    """The episode you'd most likely watch: `hint` (a path or a file name),
    else the first one, where the player starts."""
    if not videos:
        return None
    return next(
        (v for v in videos if hint and PurePath(v.path) == PurePath(hint)), None
    ) or next((v for v in videos if PurePath(v.path).name == hint), videos[0])


# ── On the Go engine ──────────────────────────────────────────────────────────


@dataclass
class _GoWarm:
    magnet: str
    touched: float
    episode_hint: str | None
    start_fraction: float
    handle: int
    generation: int  # the engine's, when opened (a restart drops handles)
    preload: int | None = None  # background preload of the likely episode
    priming: bool = False


class GoWarmer:
    """TorrentWarmer's job on the Go engine: torrents are opened there (with
    Nyaa's .torrent), and the start of the episode you'd watch gets a
    background preload (not its end: the engine fetches the index there when
    the player reads it). take() hands the open handle to GoStreamSession.
    Same limits: MAX_WARM torrents, each dropped after IDLE_SECONDS.

    Thread-safe. warm(), take() and discard() are called from the GUI thread
    (they never wait for the engine), maintain() regularly (a timer)."""

    def __init__(
        self,
        engine: EngineProcess,
        save_dir: Path,
        prebuffer: Callable[[], int],
        enabled: Callable[[], bool],
    ) -> None:
        self._engine = engine
        self._save_dir = Path(save_dir)
        self._prebuffer = prebuffer
        self._enabled = enabled
        self._pool: dict[str, _GoWarm] = {}
        self._pending: set[str] = set()  # being opened
        self._taken: set[str] = set()  # taken or discarded while being opened
        # Dropped, their handle's close still to come (on the executor): the
        # engine has their data open until then, so the cache keeps it
        self._closing: dict[str, int] = {}  # key -> closes on their way
        self._lock = threading.Lock()
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="warmup")

    def warm(
        self,
        magnet: str,
        url: str | None,
        episode_hint: str | None = None,
        start_fraction: float = 0.0,
    ) -> None:
        """Start getting `magnet` ready (no-op when off or already warm)."""
        key = info_hash(magnet)
        if not key or not self._enabled():
            return
        with self._lock:
            if self._closed or key in self._pending:
                return
            warm = self._pool.get(key)
            if warm is not None and warm.generation == self._engine.generation:
                warm.touched = time.monotonic()
                return
            self._pool.pop(key, None)  # (the engine restarted: it's gone)
            self._pending.add(key)
        self._executor.submit(self._add, key, magnet, url, episode_hint, start_fraction)

    def take(self, magnet: str) -> WarmHandle | None:
        """Hand over `magnet`'s warm handle (to stream it), if there is one."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._pool.pop(key, None)
            if key in self._pending:
                self._taken.add(key)
            if warm is None or warm.generation != self._engine.generation:
                return None
            preload = warm.preload if (warm.preload or 0) >= 0 else None
            return WarmHandle(warm.handle, warm.generation, key, preload)

    def discard(self, magnet: str) -> None:
        """Drop `magnet`'s warm torrent (e.g. it is about to be downloaded)."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._pool.pop(key, None)
            if key in self._pending:
                self._taken.add(key)
            if warm is not None:
                self._closing_add(key)
        if warm is not None:
            self._executor_close(key, warm)

    def maintain(self) -> None:
        """Preload torrents whose file list just arrived; drop idle ones (and
        all of them when turned off)."""
        now = time.monotonic()
        drop = []
        with self._lock:
            if self._closed:
                return
            enabled = self._enabled()
            for key, warm in list(self._pool.items()):
                if warm.generation != self._engine.generation:
                    self._pool.pop(key)  # the engine restarted: it's gone
                elif not enabled or now - warm.touched > IDLE_SECONDS:
                    drop.append((key, self._pool.pop(key)))
                    self._closing_add(key)
                elif warm.preload is None and not warm.priming:
                    warm.priming = True
                    self._executor.submit(self._prime, key, warm)
        for key, warm in drop:
            self._executor_close(key, warm)

    def cache_entries(self) -> set[str]:
        """Top-level names in the stream cache folder in use by warm torrents
        (and ones being opened, or dropped but not closed on the engine yet):
        the cache trimming must leave them alone."""
        with self._lock:
            keys = set(self._pool) | self._pending | set(self._closing)
        return {cache_entry_name(key) for key in keys}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pool = list(self._pool.items())
            self._pool.clear()
            for key, _ in pool:
                self._closing_add(key)
        self._executor.shutdown(wait=False, cancel_futures=True)
        for key, warm in pool:
            self._close(key, warm)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _add(
        self, key: str, magnet: str, url: str | None, hint: str | None, fraction: float
    ) -> None:
        """Open `key` (marked pending by warm()) on the engine."""
        drop: list[tuple[str, _GoWarm]] = []
        warm = None
        try:
            torrent = fetch_torrent_bytes(url, magnet, self._save_dir, key)
            with self._lock:
                if self._closed or key in self._taken:
                    return
            try:
                answer = open_torrent(self._engine, magnet, torrent)
                generation = self._engine.generation
                handle = int(answer["handle"])
            except (EngineError, KeyError, TypeError, ValueError):
                return  # a stream opens it itself
            warm = _GoWarm(magnet, time.monotonic(), hint, fraction, handle, generation)
            warm.priming = True  # (below)
            with self._lock:
                if self._closed or key in self._taken:
                    # Taken (or dropped) meanwhile: not wanted
                    drop.append((key, warm))
                    self._closing_add(key)
                    return
                self._pool[key] = warm
                while len(self._pool) > MAX_WARM:
                    oldest = min(self._pool, key=lambda k: self._pool[k].touched)
                    drop.append((oldest, self._pool.pop(oldest)))
                    self._closing_add(oldest)
        finally:
            with self._lock:
                self._pending.discard(key)
                self._taken.discard(key)
            for old_key, old in drop:
                self._close(old_key, old)
        self._prime(key, warm)  # (only reached when it was added)

    def _prime(self, key: str, warm: _GoWarm) -> None:
        """Preload the likely episode's start (or resume point), in the
        background, once the file list is there. Not on a restarted
        engine (as _close): handles are numbered per process, so the old one
        may be someone else's there; maintain() drops the warm torrent."""
        try:
            if warm.generation != self._engine.generation:
                return
            info = self._engine.request("GET", f"/t/{warm.handle}", start=False)
            if not info.get("has_metadata"):
                return  # maintain() tries again
            videos = order_episodes(videos_of(info.get("files", [])))
            video = pick_video(videos, warm.episode_hint)
            if video is None:
                warm.preload = -1  # no video: nothing to fetch
                return
            prebuffer = self._prebuffer()
            fraction = min(max(warm.start_fraction, 0.0), 1.0)
            start = max(0, int(video.size * fraction) - prebuffer // 2)
            if warm.generation != self._engine.generation:
                return  # restarted while the file list was asked for
            answer = self._engine.request(
                "POST",
                f"/t/{warm.handle}/preload",
                {
                    "file": video.index,
                    "head": prebuffer,
                    "tail": 0,  # head only: the end is read on demand
                    "resume_at": start,
                    "resume_bytes": prebuffer if start else 0,
                    "background": True,
                },
                start=False,
            )
            if warm.generation != self._engine.generation:
                return  # its id belongs to another process: neither kept nor cancelled
            with self._lock:
                taken = self._pool.get(key) is not warm
                warm.preload = int(answer["preload"])
            if taken:  # taken meanwhile: the stream cancels it, unless it missed it
                self._cancel(warm.preload)
        except (EngineError, KeyError, TypeError, ValueError):
            pass  # maintain() tries again (or the engine is gone)
        finally:
            warm.priming = False

    def _closing_add(self, key: str) -> None:
        """Note a close on its way (the caller holds the lock; _close ends it)."""
        self._closing[key] = self._closing.get(key, 0) + 1

    def _executor_close(self, key: str, warm: _GoWarm) -> None:
        """Close off the GUI thread (a request to the engine). `key` was
        marked closing (_closing_add) by the caller."""
        try:
            self._executor.submit(self._close, key, warm)
        except RuntimeError:  # shut down
            self._close(key, warm)

    def _cancel(self, preload: int | None) -> None:
        if preload is None or preload < 0:
            return
        try:
            self._engine.request("POST", f"/p/{preload}/cancel", {}, start=False)
        except EngineError:
            pass

    def _close(self, key: str, warm: _GoWarm) -> None:
        """Close the warm handle. Its data stays in the stream cache folder,
        trimmed with it (a stream of it keeps its own handle open). `key`
        leaves cache_entries() only once this is done (marked closing by
        the caller, see _closing_add)."""
        try:
            if warm.generation != self._engine.generation:
                return  # gone with the engine's restart
            self._engine.request(
                "POST", f"/t/{warm.handle}/close", {"delete": False}, start=False
            )
        except EngineError:
            pass
        finally:
            with self._lock:
                left = self._closing.get(key, 0) - 1
                if left > 0:
                    self._closing[key] = left
                else:
                    self._closing.pop(key, None)
