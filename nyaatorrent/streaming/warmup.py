"""Get torrents ready to play before Watch is pressed.

When a result's details or episode list are opened, its torrent is added in
the background: the file list comes from Nyaa's .torrent, peers get connected,
and the first few MB of the episode you'd watch (plus its end, where players
read the index) are fetched at low priority. Pressing Watch then takes over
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
    note_removed,
    piece_range,
    stream_params,
    video_files_of,
    wait_until_removed,
)
from nyaatorrent.streaming.episodes import fetch_torrent, info_hash, save_metadata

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
