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
from collections.abc import Callable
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
from nyaatorrent.streaming.episodes import fetch_torrent, info_hash

MAX_WARM = 3  # torrents kept ready at once (the oldest is dropped)
IDLE_SECONDS = 5 * 60  # dropped when not watched within this time
WARM_PIECE_PRIORITY = 1  # lowest: never competes with real downloads/streams
PRIME_WAIT = 2.0  # seconds, at most, for libtorrent to apply file priorities


@dataclass
class _Warm:
    handle: lt.torrent_handle
    touched: float
    episode_hint: str | None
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
        self._pending: set[str] = set()
        # Taken by a stream while still being added: don't add it after all
        self._taken: set[str] = set()
        self._lock = threading.Lock()
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="warmup")

    def warm(
        self, magnet: str, url: str | None, episode_hint: str | None = None
    ) -> None:
        """Start getting `magnet` ready (no-op when off or already warm)."""
        key = info_hash(magnet)
        if not key or not self._enabled():
            return
        with self._lock:
            if self._closed:
                return
            if key in self._pool:
                self._pool[key].touched = time.monotonic()
                return
            if key in self._pending:
                return
            self._pending.add(key)
        self._executor.submit(self._add, key, magnet, url, episode_hint)

    def _add(self, key: str, magnet: str, url: str | None, hint: str | None) -> None:
        try:
            wait_until_removed(key)  # a stream of it was just stopped
            if self._session.find_torrent(lt.sha1_hash(bytes.fromhex(key))).is_valid():
                return  # already downloading or streaming
            params = stream_params(magnet, str(self._save_dir))
            if url and params.ti is None:
                try:
                    info = fetch_torrent(url, magnet, self._save_dir)
                    if str(info.info_hashes().v1) == key:
                        params.ti = info
                except OSError:
                    pass  # peers will send the file list
            primed = False
            if params.ti is not None:
                # File list known: add it already primed (see _plan)
                plan = self._plan(params.ti, hint)
                if plan is not None:
                    params.file_priorities, params.piece_priorities = plan
                primed = True
            with self._lock:
                if self._closed or key in self._taken:
                    return
                try:
                    handle = self._session.add_torrent(params)
                except RuntimeError:
                    return  # added meanwhile (a download or a stream)
                warm = _Warm(handle, time.monotonic(), hint, primed)
                self._pool[key] = warm
                self._evict_over_limit()
        finally:
            with self._lock:
                self._pending.discard(key)
                self._taken.discard(key)

    def take(self, magnet: str) -> lt.torrent_handle | None:
        """Hand over `magnet`'s warm torrent (to stream it), if there is one."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._pool.pop(key, None)
            if key in self._pending:
                self._taken.add(key)
        if warm is not None and warm.handle.is_valid():
            return warm.handle
        return None

    def discard(self, magnet: str) -> None:
        """Drop `magnet`'s warm torrent (e.g. it is about to be downloaded)."""
        key = info_hash(magnet)
        with self._lock:
            warm = self._pool.pop(key, None)
            if key in self._pending:
                self._taken.add(key)  # still being added: don't add it after all
        if warm is not None:
            self._remove(warm)

    def maintain(self) -> None:
        """Prime torrents whose file list just arrived; drop idle ones."""
        now = time.monotonic()
        drop = []
        with self._lock:
            enabled = self._enabled()
            for key, warm in list(self._pool.items()):
                if not enabled or now - warm.touched > IDLE_SECONDS:
                    drop.append(self._pool.pop(key))
                elif not warm.primed:
                    self._prime(warm)
        for warm in drop:
            self._remove(warm)

    def cache_entries(self) -> set[str]:
        """Top-level names in the stream cache folder in use by warm torrents:
        their folder (or file) and their part file (the cache trimming must
        leave them alone)."""
        with self._lock:
            handles = [w.handle for w in self._pool.values()]
        names = set()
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
            pool, self._pool = list(self._pool.values()), {}
        self._executor.shutdown(wait=False, cancel_futures=True)
        for warm in pool:
            self._remove(warm)

    # ── Internals (called with the lock held, except the last two) ───────────

    def _plan(
        self, info: lt.torrent_info, hint: str | None
    ) -> tuple[list[int], list[int]] | None:
        """(file priorities, piece priorities) that fetch the start and end of
        the episode you'd most likely watch; None if there's no video.

        The files those pieces touch get the lowest priority, not 0, and every
        other piece 0, so nothing more is downloaded. Not 0: libtorrent keeps
        what it gets of files at priority 0 in its ".parts" file and copies it
        out when the file is chosen, and that copy fails on a piece still
        half-downloaded ("file too short"), which pauses the torrent and drops
        every peer. Picking the warm episode would do exactly that.
        """
        videos = video_files_of(info)
        if not videos:
            return None
        video = next((v for v in videos if hint and v.path == hint), None) or next(
            (v for v in videos if PurePath(v.path).name == hint), videos[0]
        )
        pieces = set(piece_range(info, video, 0, self._prebuffer()))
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

    def _prime(self, warm: _Warm) -> None:
        """Prime a torrent added from a magnet, once peers sent its file list
        (torrents added with the file list are primed as added, see _plan)."""
        try:
            if not warm.handle.status().has_metadata:
                return  # magnet only: wait for peers to send the file list
            plan = self._plan(warm.handle.torrent_file(), warm.episode_hint)
            if plan is None:
                warm.primed = True
                return
            warm.handle.prioritize_files(plan[0])
            warm.primed = True
            self._executor.submit(self._prime_pieces, warm, plan)
        except RuntimeError:
            warm.primed = True  # handle gone (or closing): maintain() drops it

    def _prime_pieces(self, warm: _Warm, plan: tuple[list[int], list[int]]) -> None:
        """Second half of _prime. libtorrent applies file priorities in the
        background and then resets every piece priority from them (meanwhile
        the whole files would download), so set the pieces right after."""
        file_priorities, piece_priorities = plan
        deadline = time.monotonic() + PRIME_WAIT
        try:
            while (
                warm.handle.get_file_priorities() != file_priorities
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            with self._lock:
                if any(w is warm for w in self._pool.values()):  # not taken meanwhile
                    warm.handle.prioritize_pieces(piece_priorities)
        except RuntimeError:
            pass  # removed meanwhile

    def _evict_over_limit(self) -> None:
        while len(self._pool) > MAX_WARM:
            oldest = min(self._pool, key=lambda k: self._pool[k].touched)
            warm = self._pool.pop(oldest)
            threading.Thread(target=self._remove, args=(warm,), daemon=True).start()

    def _remove(self, warm: _Warm) -> None:
        # The few MB fetched stay in the stream cache folder, trimmed with it
        try:
            key = str(warm.handle.info_hashes().v1)
            self._session.remove_torrent(warm.handle)
            note_removed(key, warm.handle)
        except RuntimeError:
            pass
