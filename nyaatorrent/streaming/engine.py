"""Download a torrent's video file in playback order and read it while it downloads.

How it works:
- The torrent is added to the shared libtorrent session and only the chosen
  video file is downloaded, rarest pieces first like a normal download (that
  gets the most out of every peer).
- When the player asks for bytes at some offset, read() gives the pieces
  covering that offset (plus a read-ahead window) a short deadline so
  libtorrent fetches them first, waits until the needed piece is on disk,
  and returns the bytes. Seeking just moves where the deadlines go.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath

import libtorrent as lt
from release_picker import info_hash_of

from nyaatorrent.backend.torrent_service import EXTRA_TRACKERS

VIDEO_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".m4v",
    ".avi",
    ".webm",
    ".mov",
    ".ts",
    ".wmv",
    ".flv",
}

MB = 1024 * 1024
READ_AHEAD = 16 * MB  # minimum bytes to prioritize after the play position
# Players read the end first (MKV cues, MP4 index). libtorrent only: the Go
# engine (go_engine) is reader-driven and fetches the end when it's read.
TAIL_SIZE = 4 * MB
PREBUFFER = 5 * MB  # default: start of the file needed before playback starts
# Saved torrent metadata, so cached episodes can be replayed without peers
METADATA_DIR_NAME = ".meta"
POLL_INTERVAL = 0.05  # seconds between "is the piece here yet?" checks
DEADLINE_REFRESH = 2.0  # seconds before re-sending deadlines while waiting
# Deadlines of consecutive pieces are this far apart. Close together on
# purpose: libtorrent only fetches pieces due within about a second in its
# time-critical mode, and the rest are picked like any other piece of the
# episode (same priority), so spacing them by the bitrate made seeks slower.
DEADLINE_STEP_MS = 50
# Preloading the next episode: deadlines this far out, so the playing episode's
# pieces always come first. Set again every PREFETCH_REARM seconds: a passed
# deadline would put them before the playing episode's later pieces.
PREFETCH_DEADLINE_MS = 30_000
PREFETCH_REARM = 5.0
LOW_PRIORITY = 2  # file priority of a preloaded episode (playing one: 7)
NEIGHBOUR_PRIORITY = 1  # files sharing a piece with those (see _apply_file_priorities)
PRIORITY_WAIT = 2.0  # seconds, at most, for libtorrent to apply file priorities
# Stuck streams (see check_health)
HEALTH_CHECK_EVERY = 2.0  # seconds between checks
RETRY_EVERY = 10.0  # seconds between attempts to clear a torrent error
MAX_RETRIES = 3  # per episode; after that the error just stays on screen
STALL_GRACE = 15.0  # seconds without peers or data before looking for more
REANNOUNCE_EVERY = 30.0  # seconds between those lookups
FINISHED_GRACE = 5.0  # seconds after a priority change before "finished" counts
LAGGING_PIECE_GRACE = 15.0  # seconds buffering waits on the same pieces
# Hold the rest of the episode back (low piece priorities) until playback can
# start, see _startup_priorities. Off: in real swarms the start came later
# with it (8-30 s against 6-7 s), and the read-ahead wasn't there yet when
# the player read on (9-10 s stalls right after the first frame)
STARTUP_HOLD_BACK = False
CHECKING_STATES = {
    lt.torrent_status.checking_files,
    lt.torrent_status.checking_resume_data,
}

log = logging.getLogger(__name__)


class StreamClosedError(Exception):
    """Raised by read() once the stream has been closed."""


@dataclass(frozen=True)
class VideoFile:
    index: int  # file index inside the torrent
    path: str  # path relative to the save folder
    size: int

    @property
    def name(self) -> str:
        return PurePath(self.path).name


def video_files_of(info: lt.torrent_info) -> list[VideoFile]:
    """A torrent's video files in watching order (see order_episodes)."""
    from nyaatorrent.streaming.episodes import order_episodes  # (imports this)

    files = info.files()
    videos = [
        VideoFile(i, files.file_path(i), files.file_size(i))
        for i in range(files.num_files())
        if PurePath(files.file_path(i)).suffix.lower() in VIDEO_EXTENSIONS
    ]
    return order_episodes(videos)


def stream_params(magnet: str, save_dir: str) -> lt.add_torrent_params:
    """libtorrent params for streaming `magnet` into `save_dir`: nothing is
    downloaded until a file is chosen, and saved metadata is used if any."""
    params = lt.parse_magnet_uri(magnet)
    params.save_path = save_dir
    params.storage_mode = lt.storage_mode_t.storage_mode_sparse
    params.trackers = list(params.trackers) + [
        t for t in EXTRA_TRACKERS if t not in params.trackers
    ]
    # Not auto-managed, so libtorrent's download queue never pauses it. Magnet
    # params start paused and only the queue would unpause them, so clear
    # that flag too or the stream would never start.
    params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
    # Every file starts unwanted: only what the player picks gets downloaded
    params.flags |= lt.torrent_flags.default_dont_download
    # Watched before (stream cache): reuse the saved metadata, so libtorrent
    # checks the data already on disk at once, even with no peers online
    meta_path = metadata_path(save_dir, str(params.info_hashes.v1))
    if meta_path.is_file():
        try:
            params.ti = lt.torrent_info(str(meta_path))
        except RuntimeError:  # corrupt: fetch it again
            meta_path.unlink(missing_ok=True)
    return params


def metadata_path(save_dir: str, info_hash: str) -> Path:
    return Path(save_dir) / METADATA_DIR_NAME / f"{info_hash}.torrent"


def piece_range(
    info: lt.torrent_info, video: VideoFile, offset: int, length: int
) -> range:
    """Pieces covering bytes [offset, offset+length) of `video`."""
    end = min(offset + length, video.size) - 1
    if end < offset:
        return range(0)
    first = info.map_file(video.index, offset, 1).piece
    last = info.map_file(video.index, end, 1).piece
    return range(first, last + 1)


# Torrents being removed (info hash -> handle). libtorrent removes them in the
# background, and adding the same torrent before that's done leaves the new
# one without peers or data (the old one still holds the connections and
# deletes the files), so wait_until_removed() is called first.
_closing: dict[str, lt.torrent_handle] = {}
_closing_lock = threading.Lock()
REMOVE_WAIT = 5.0  # seconds, at most


def wait_until_removed(info_hash: str, timeout: float = REMOVE_WAIT) -> None:
    """Block until a stream of this torrent closed just before is gone."""
    with _closing_lock:
        handle = _closing.get(info_hash)
    if handle is None:
        return
    deadline = time.monotonic() + timeout
    try:
        while handle.is_valid() and time.monotonic() < deadline:
            time.sleep(0.05)
    except RuntimeError:
        pass
    with _closing_lock:
        if _closing.get(info_hash) is handle:
            del _closing[info_hash]


def note_removed(info_hash: str, handle: lt.torrent_handle) -> None:
    """Record that `handle` was just removed (see wait_until_removed)."""
    with _closing_lock:
        _closing[info_hash] = handle


class StreamSession:
    """One torrent being streamed. Thread-safe: read() runs on server threads."""

    def __init__(
        self,
        session: lt.session,
        magnet: str,
        save_dir: str,
        prebuffer: int = PREBUFFER,
        read_ahead_seconds: int = 60,
        torrent_url: str | None = None,
        handle: lt.torrent_handle | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        """`prebuffer` is how many bytes must be downloaded before playback
        starts; a bigger buffer starts later but stutters less.
        `read_ahead_seconds` is how much video to fetch ahead of the play
        position once the duration is known (see set_duration).
        `torrent_url` is the torrent's .torrent file on Nyaa: fetched at once,
        so playback doesn't wait for peers to send the file list.
        `handle` is the same torrent already added and connected to peers
        (see warmup.TorrentWarmer): it is taken over instead of added.
        With `on_close`, `handle` is a running download being watched: it is
        shared, not owned. Its files and priorities are left alone (only
        deadlines are set), it isn't removed on close, and on_close is called
        instead."""
        os.makedirs(save_dir, exist_ok=True)
        self.info_hash = info_hash_of(magnet) or ""
        if handle is None or not handle.is_valid():
            wait_until_removed(self.info_hash)  # before the cached metadata check
        params = stream_params(magnet, save_dir)
        self._meta_path = metadata_path(save_dir, self.info_hash)

        self._session = session
        self._save_dir = save_dir
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._info: lt.torrent_info | None = None
        self.file: VideoFile | None = None
        self._last_read_end = 0  # used to detect seeks
        self._start_offset = 0  # where playback starts (resume point)
        self._prebuffer = max(MB, prebuffer)
        self._read_ahead_seconds = read_ahead_seconds
        # Fetch further ahead with a bigger buffer, so it stays ahead of playback
        self._read_ahead = max(READ_AHEAD, 3 * self._prebuffer)
        self._prefetched: int | None = None  # file index of the preloaded episode
        self._prefetched_video: VideoFile | None = None
        self._prefetch_armed = 0.0  # when its deadlines were last set
        # Bumped whenever the deadlines are cleared (seek, switch, recheck), so
        # every reader sends its own again
        self._deadline_gen = 0
        self._readers = threading.local()  # per server thread: see _schedule
        self._file_priorities: list[int] | None = None  # last applied (identity)
        self._priority_lock = threading.Lock()
        self._wants_changed = 0.0  # last priority change (see _wants_settled)
        self._held_back: list[int] = []  # old read-ahead after a jump (_hold_back)
        self._starting = False  # holding back all but the start (_startup_pieces)
        self._on_close = on_close
        self.shared = on_close is not None  # a download's torrent (see above)
        # Stuck-stream detection (see check_health)
        self.problem = ""  # why the stream gets no data, "" when it's fine
        self._health_lock = threading.Lock()  # read() rechecks from server threads
        self._next_health_check = 0.0
        self._retries = 0
        self._last_retry = -RETRY_EVERY
        self._rechecking = False
        self._stalled_since: float | None = None
        self._last_downloaded = -1
        self._last_reannounce = 0.0
        self._last_write_retry = -RETRY_EVERY
        self._lagging: set[int] = set()  # missing start pieces, last check
        self._lagging_since = 0.0
        if handle is not None and handle.is_valid():
            self.handle = handle
        else:
            # Raises RuntimeError if this torrent is already in the session
            self.handle = session.add_torrent(params)
        if torrent_url and not self.has_metadata():
            threading.Thread(
                target=self._fetch_metadata,
                args=(torrent_url, magnet),
                name="stream-metadata",
                daemon=True,
            ).start()

    def _fetch_metadata(self, url: str, magnet: str) -> None:
        """Get the file list from Nyaa's .torrent instead of waiting for peers.
        libtorrent checks it against the info hash, so a wrong file can't
        take the torrent's place."""
        from nyaatorrent.streaming.episodes import fetch_torrent  # uses this module

        try:
            info = fetch_torrent(url, magnet, Path(self._save_dir))
            if not self._closed.is_set() and not self.has_metadata():
                self.handle.set_metadata(info.info_section())
        except (OSError, RuntimeError):
            pass  # peers will send the file list instead

    # ── Metadata and file selection ───────────────────────────────────────────

    def has_metadata(self) -> bool:
        return bool(self.handle.status(0).has_metadata)

    def name(self) -> str:
        return self.handle.status().name or "Unknown"

    def video_files(self) -> list[VideoFile]:
        """Video files in the torrent, sorted by path. Requires metadata."""
        # Files start unwanted (default_dont_download). Not setting them all to
        # 0 here: a torrent that wants nothing counts as finished and drops its
        # seeds, right before select() needs them.
        return video_files_of(self._torrent_info())

    def select(self, video: VideoFile, start_fraction: float = 0.0) -> None:
        """Start streaming `video` (or switch to it); other files are skipped.

        `start_fraction` (0-1) is roughly where playback will start, e.g. when
        resuming; that part is downloaded before playback too.
        """
        self.handle.clear_piece_deadlines()  # drop the previous file's urgent pieces
        self._deadline_gen += 1
        self._last_read_end = 0
        self._prefetched = self._prefetched_video = None
        self._retries = 0
        was_finished = self.handle.status(0).is_finished  # (0: the cheap fields)
        # Back off a little: the resume estimate (time / duration) is rough
        estimate = int(video.size * min(max(start_fraction, 0.0), 1.0))
        with self._priority_lock:  # (prebuffer_status runs on another thread)
            self._start_offset = max(0, estimate - self._prebuffer // 2)
            self.file = video
            self._starting = not self.shared  # (see _startup_pieces)
            self._held_back = []  # (new file priorities reset those)
        if not self.shared:  # a download keeps getting all its files
            self._apply_file_priorities()
        if was_finished:
            self._find_peers_again()
        self._prioritize_start()

    def _apply_file_priorities(self) -> None:
        """Download the playing episode (and the preloaded one), nothing else.

        The files sharing their first or last piece get the lowest priority
        with every other piece of theirs off, not priority 0: libtorrent keeps
        what it gets of priority-0 files in its ".parts" file and copies it out
        when the file is wanted later, and that copy fails on a piece still
        half-downloaded ("file too short"), which pauses the torrent and drops
        every peer. Switching to the next episode would do exactly that.
        """
        info = self._torrent_info()
        files = info.files()
        wanted = {self.file.index: 7}
        if self._prefetched is not None:
            wanted[self._prefetched] = LOW_PRIORITY
        priorities = [0] * files.num_files()
        wanted_pieces: set[int] = set()
        neighbours: set[int] = set()
        for index, priority in wanted.items():
            priorities[index] = priority
            if files.file_size(index) <= 0:
                continue
            first = info.map_file(index, 0, 1).piece
            last = info.map_file(index, files.file_size(index) - 1, 1).piece
            wanted_pieces.update(range(first, last + 1))
            for piece in (first, last):
                for part in info.map_block(piece, 0, info.piece_size(piece)):
                    if not files.file_flags(part.file_index) & files.flag_pad_file:
                        neighbours.add(part.file_index)
        neighbours -= wanted.keys()
        unwanted: set[int] = set()
        for index in neighbours:
            priorities[index] = NEIGHBOUR_PRIORITY
            first = info.map_file(index, 0, 1).piece
            last = info.map_file(index, files.file_size(index) - 1, 1).piece
            unwanted.update(range(first, last + 1))
        unwanted -= wanted_pieces
        self._file_priorities = priorities
        self._wants_changed = time.monotonic()
        self.handle.prioritize_files(priorities)
        if unwanted or self._starting:
            threading.Thread(
                target=self._skip_pieces,
                args=(priorities, sorted(unwanted)),
                name="stream-priorities",
                daemon=True,
            ).start()

    def _skip_pieces(self, priorities: list[int], pieces: list[int]) -> None:
        """Second half of _apply_file_priorities. libtorrent applies file
        priorities in the background and then resets every piece priority from
        them, so turn the pieces off once that's done (and hold back the
        playing episode's other pieces while it starts, see _startup_pieces)."""
        deadline = time.monotonic() + PRIORITY_WAIT
        try:
            while (
                self.handle.get_file_priorities() != priorities
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            with self._priority_lock:
                if self._file_priorities is not priorities or self._closed.is_set():
                    return
                changes = [(piece, 0) for piece in pieces]
                if self._starting and not self._missing_start_pieces():
                    # Already here (e.g. a warm torrent): playback can start
                    # now, nothing to hold the rest back for
                    self._starting = False
                if self._starting:
                    changes += self._startup_priorities()
                if changes:
                    self._wants_changed = time.monotonic()
                    self.handle.prioritize_pieces(changes)
        except RuntimeError:
            pass  # closed meanwhile

    def _startup_pieces(self) -> list[int]:
        """The playing episode's pieces held back until playback can start:
        all but what the player needs first (_start_pieces), so libtorrent
        picks those first and the start isn't spread over the episode."""
        video = self.file
        if video is None or video.size <= 0:
            return []
        urgent = self._start_pieces()
        return [p for p in self._piece_range(0, video.size) if p not in urgent]

    def _startup_priorities(self) -> list[tuple[int, int]]:
        """Piece priorities while starting (see _startup_pieces): low, never
        0. With 0 the torrent wanted only a few pieces: the peers went
        idle, it counted as finished once they were in (in a real swarm the
        start stalled and the read-ahead never came). Piece priorities, not
        file ones, so nothing goes to ".parts" (see _apply_file_priorities)."""
        if not STARTUP_HOLD_BACK:
            return []
        # The read-ahead after the start position next (no deadlines: the start
        # pieces still win), so it's partly here when the player reads on
        ahead = set(self._piece_range(self._start_offset, self._read_ahead))
        return [(p, 4 if p in ahead else 1) for p in self._startup_pieces()]

    def _end_startup(self, video: VideoFile | None = None) -> None:
        """Playback can start (or started): want the whole episode again.
        With `video`: only if that's still the one selected."""
        if not self._starting:
            return
        with self._priority_lock:
            if not self._starting or (video is not None and self.file is not video):
                return
            self._starting = False
            self._wants_changed = time.monotonic()
            if not self._closed.is_set():
                self.handle.prioritize_pieces(
                    [(piece, 7) for piece in self._startup_pieces()]
                )

    def _prioritize_start(self) -> None:
        """Deadlines for what the player reads first: the end, then the start
        (and the resume point)."""
        video = self.file
        # Needed before playback can start (see _start_pieces): all due now
        urgent = list(self._piece_range(0, self._prebuffer))
        if self._start_offset:
            urgent += self._piece_range(self._start_offset, self._prebuffer)
        urgent += self._piece_range(max(0, video.size - TAIL_SIZE), TAIL_SIZE)
        self._set_deadlines(dict.fromkeys(urgent), 0, DEADLINE_STEP_MS)

    # ── Reading ───────────────────────────────────────────────────────────────

    def read(
        self,
        offset: int,
        length: int,
        cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        """Return up to `length` bytes at `offset`, waiting for them to download.

        May return fewer bytes than asked (never more than to the end of the
        current piece), so the caller can send data as soon as it arrives.
        Raises StreamClosedError once the stream is closed, another episode
        is selected, or `cancelled()` (checked while waiting) returns True.
        """
        video = self.file
        if video is None:
            raise StreamClosedError("No file selected")
        length = min(length, video.size - offset)
        if length <= 0:
            return b""

        try:
            self._check_wanted(video, cancelled)
            info = self._torrent_info()
            request = info.map_file(video.index, offset, 1)
            piece, start = request.piece, request.start
            length = min(length, info.piece_size(piece) - start)
            self._schedule(video, offset, piece)
            while True:
                self._wait_for_piece(video, offset, piece, cancelled)
                try:
                    data = self._read_from_disk(video, offset, length)
                    if self.handle.have_piece(piece):
                        break
                    # A recheck started while we read (e.g. the file was cut
                    # short and libtorrent filled it up with zeros): what we
                    # read may be gone, so wait for the piece again
                except OSError:
                    self._check_wanted(video, cancelled)  # (closing deletes files)
                    # libtorrent has the piece but the file doesn't (deleted or
                    # cut short behind its back): check the data again, so
                    # what's gone is downloaded again, and wait for it
                    if not self._recheck("downloaded data is missing from the disk"):
                        raise
        except RuntimeError as exc:
            # "invalid torrent handle": the stream was closed while we waited
            raise StreamClosedError("Stream closed") from exc

        # Not wanted any more (e.g. the player seeked meanwhile): don't let it
        # move the read position back, the next read would look like a jump
        self._check_wanted(video, cancelled)
        end = offset + len(data)
        self._readers.end = end
        if self.file is video:
            self._last_read_end = end
        return data

    def _check_wanted(
        self, video: VideoFile, cancelled: Callable[[], bool] | None = None
    ) -> None:
        """Raise StreamClosedError if a read of `video` is no longer wanted."""
        if self._closed.is_set():
            raise StreamClosedError("Stream closed")
        if self.file is not video:
            # Another episode was selected: this one's pieces aren't wanted any
            # more, and waiting on them would only hold the thread forever
            raise StreamClosedError("Switched to another episode")
        if cancelled is not None and cancelled():
            raise StreamClosedError("Request cancelled")

    def _schedule(self, video: VideoFile, offset: int, piece: int) -> None:
        """Deadlines for a read at `offset`: the read-ahead window after it.

        Not re-sent on every read (each is a call into libtorrent per piece):
        only after a jump, when the deadlines were cleared, or once the
        reader moved a quarter of the window on. Each server thread (one per
        player connection) is tracked on its own, so two connections reading
        at different places don't take each other for seeks.
        """
        self._end_startup()  # the player is reading: playback started
        reader = self._readers
        own = getattr(reader, "video", None) is video
        last_end = reader.end if own else self._last_read_end
        if not (last_end <= offset <= last_end + self._read_ahead) or self._skipped(
            video, last_end, offset, piece
        ):
            # The player jumped (seek, or reading the file's index): drop the
            # old deadlines so they don't compete with what is needed now.
            self.handle.clear_piece_deadlines()
            self._deadline_gen += 1
            # Where the player is now, also for the next connection: else after
            # quick seeks (each cancelled before any data) the last one would
            # compare with the position before them, and might keep the
            # deadlines of the one before
            self._last_read_end = offset
            self._prioritize(offset, self._read_ahead, first_ms=0)
            self._hold_back(video, last_end, offset)
            self._arm_prefetch(force=True)  # its deadlines went too
        elif (
            not own
            or reader.gen != self._deadline_gen
            or not reader.anchor <= piece < reader.anchor + self._window_step()
        ):
            self._prioritize(offset, self._read_ahead)
        else:
            return
        reader.video, reader.gen, reader.anchor = video, self._deadline_gen, piece
        reader.end = offset

    def _hold_back(self, video: VideoFile, old: int, new: int) -> None:
        """After a jump from `old` to `new`: the old read-ahead window's
        pieces down to priority 1 until the next jump, so requests go to the
        new position first instead of finishing the old window (all of the
        episode is at the same priority otherwise). Piece priorities only:
        the file keeps its priority, so nothing goes to ".parts"."""
        if self.shared:
            return  # (a download's priorities are the user's)
        with self._priority_lock:
            if self._starting or self.file is not video:
                return
            new_window = set(self._piece_range(new, self._read_ahead, video))
            held = [
                p
                for p in self._piece_range(old, self._read_ahead, video)
                if p not in new_window
            ]
            changes = [(p, 7) for p in self._held_back if p not in held]
            changes += [(p, 1) for p in held]
            self._held_back = held
            if changes:
                self.handle.prioritize_pieces(changes)

    def _skipped(
        self, video: VideoFile, last_end: int, offset: int, piece: int
    ) -> bool:
        """Whether a read at `offset` (in `piece`) jumped forward over data
        that isn't here (a seek shorter than the read-ahead): then it's a
        seek too, or the pieces before it, due earlier, would all come first.
        Not when everything the player reads next is here already (the file's
        index at the end, read while the start still downloads). Cheap for
        sequential reads: only looks when the read skipped whole pieces."""
        if last_end >= video.size:
            return False
        have = self.handle.have_piece
        first = self._torrent_info().map_file(video.index, last_end, 1).piece
        if piece <= first + 1 or all(have(p) for p in range(first, piece)):
            return False
        if not have(piece):
            return True
        # The piece itself is here, but is what follows it? (Else the player
        # gets a little and then waits for the skipped pieces to come first)
        return not all(
            have(p) for p in self._piece_range(offset, self._read_ahead, video)
        )

    def _window_step(self) -> int:
        """Pieces a reader moves on before its deadlines are sent again."""
        piece_length = self._torrent_info().piece_length()
        return max(1, self._read_ahead // piece_length // 4)

    def _wait_for_piece(
        self,
        video: VideoFile,
        offset: int,
        piece: int,
        cancelled: Callable[[], bool] | None,
    ) -> None:
        last_refresh = time.monotonic()
        while not self.handle.have_piece(piece):
            self._check_wanted(video, cancelled)
            if time.monotonic() - last_refresh > DEADLINE_REFRESH:
                # Still not here: send the deadlines again (e.g. a recheck or
                # the priorities being applied reset them). Never with
                # reset_piece_deadline: see _prebuffer_status
                self._prioritize(offset, self._read_ahead, first_ms=0)
                last_refresh = time.monotonic()
            self._closed.wait(POLL_INTERVAL)
        self._check_wanted(video)

    def _read_from_disk(self, video: VideoFile, offset: int, length: int) -> bytes:
        path = os.path.join(self._save_dir, video.path)
        # The piece is verified, but the file write can lag a moment behind
        for _ in range(100):
            if self._closed.is_set():
                raise StreamClosedError("Stream closed")
            try:
                with open(path, "rb") as fh:
                    fh.seek(offset)
                    data = fh.read(length)
                if len(data) == length:
                    return data
            except FileNotFoundError:
                pass
            self._closed.wait(POLL_INTERVAL)
        raise OSError(f"Could not read {video.name} at offset {offset}")

    def set_duration(self, duration_ms: int) -> None:
        """Turn the read-ahead time into bytes using the episode's bitrate."""
        video = self.file
        if video is None or duration_ms <= 0:
            return
        bytes_per_second = video.size / (duration_ms / 1000)
        self._read_ahead = max(
            READ_AHEAD,
            3 * self._prebuffer,
            int(bytes_per_second * self._read_ahead_seconds),
        )

    def prefetch(self, video: VideoFile) -> None:
        """Preload what `video` (the next episode) needs before it can play:
        its start and end. Low priority with late deadlines, so the playing
        episode keeps coming first. Switching to it then starts at once."""
        if self._closed.is_set() or self.file is None or video.index == self.file.index:
            return
        try:
            if self._prefetched == video.index:
                self._arm_prefetch()  # (called again and again by the player)
                return
            if self.shared and self.handle.file_priority(video.index) == 0:
                # Not part of the download: a deadline would make libtorrent
                # want it, and its data would end up in the ".parts" file
                return
            self._prefetched, self._prefetched_video = video.index, video
            if not self.shared:
                was_finished = self.handle.status().is_finished
                self._apply_file_priorities()
                if was_finished:  # the playing episode is fully downloaded
                    self._find_peers_again()
            self._arm_prefetch(force=True)
        except RuntimeError:
            pass  # closed meanwhile

    def _arm_prefetch(self, force: bool = False) -> None:
        """(Re)set the preloaded episode's deadlines, PREFETCH_DEADLINE_MS out."""
        video = self._prefetched_video
        now = time.monotonic()
        if (
            video is None
            or self._prefetched != video.index
            or (not force and now - self._prefetch_armed < PREFETCH_REARM)
        ):
            return
        self._prefetch_armed = now
        for offset, length in (
            (0, self._prebuffer),
            (max(0, video.size - TAIL_SIZE), TAIL_SIZE),
        ):
            self._prioritize(offset, length, PREFETCH_DEADLINE_MS, video)

    def _find_peers_again(self) -> None:
        """Ask trackers and the DHT for peers now. A finished torrent (one that
        wanted nothing more, e.g. a warm one whose first MB arrived) was
        dropped by the seeds, and nothing reconnects them on its own until
        the next regular announce, often many minutes later."""
        self.handle.force_reannounce()
        self.handle.force_dht_announce()
        if not self.shared and self.handle.status().num_peers == 0:
            self._reconnect_known_peers()

    def _reconnect_known_peers(self) -> None:
        """Make libtorrent try the peers it already knows again. It doesn't on
        its own: its count of peers worth trying stays 0 once the torrent was
        finished (or rechecked), and it gives up on peers that failed a few
        times, so a known seed is never retried and announces returning the
        same peers don't help. Any max_failcount change recounts; resuming
        retries the given up ones."""
        failcount = self._session.get_settings()["max_failcount"]
        self._session.apply_settings({"max_failcount": failcount + 1})
        self._session.apply_settings({"max_failcount": failcount})
        self.handle.pause()
        self.handle.resume()

    # ── Stuck streams ─────────────────────────────────────────────────────────

    def check_health(self) -> str:
        """Notice a stream that stopped getting data and get it going again.
        Cheap: call it often, it only looks every few seconds. Returns why
        the stream is stuck (also kept in `problem`), "" when it's fine."""
        now = time.monotonic()
        if self._closed.is_set() or self.file is None or now < self._next_health_check:
            return self.problem
        self._next_health_check = now + HEALTH_CHECK_EVERY
        try:
            self._arm_prefetch()
            self.problem = self._check_health(now)
        except RuntimeError:
            self.problem = ""  # closed meanwhile
        return self.problem

    def _check_health(self, now: float) -> str:
        st = self.handle.status()
        if st.state in CHECKING_STATES:
            self._stalled_since = None
            return "checking the downloaded data"
        if self._rechecking:  # a recheck we started is done: it reset the deadlines
            self._rechecking = False
            self._restore_priorities()
            self._find_peers_again()  # the error or pause dropped every peer
        video = self.file
        done = self.handle.file_progress(lt.torrent_handle.piece_granularity)
        if done[video.index] >= video.size:
            self._stalled_since = None
            return ""  # the whole episode is here: nothing left to get stuck on
        if st.errc.value():
            return self._on_error(st)
        if self.shared:
            # A download: pausing it and its priorities are the user's call
            if st.flags & lt.torrent_flags.paused:
                return "the download is paused"
            return self._check_peers(st, now)
        if st.flags & lt.torrent_flags.auto_managed:
            self.handle.unset_flags(lt.torrent_flags.auto_managed)  # (queue pauses)
        if st.flags & lt.torrent_flags.paused:
            # Nothing pauses a stream on purpose (pausing playback doesn't pause
            # the torrent). Paused, its files were closed and may have changed
            # meanwhile (libtorrent would take the zeros of a file cut short
            # for downloaded data), so check them while resuming.
            if not self._recheck("it was paused"):
                self.handle.resume()
            return "resuming the paused download"
        if st.flags & lt.torrent_flags.upload_mode:
            # Set by libtorrent after a failed disk write (e.g. disk full), and
            # only lifted on its own after minutes. Cheap to retry: keep at it,
            # so it carries on as soon as the disk is writable again.
            if now - self._last_write_retry >= RETRY_EVERY:
                log.warning("Stream %s can't write to the disk, retrying", st.name)
                self._last_write_retry = now
                self.handle.unset_flags(lt.torrent_flags.upload_mode)
            return "can't write to the disk, retrying"
        if self._starting and not self._missing_start_pieces():
            self._end_startup()  # (the player normally does, in prebuffer_status)
        if st.is_finished and not self._starting and self._wants_settled(now):
            # Wants nothing although the episode isn't all here: something reset
            # its priorities, and the seeds left once it counted as finished
            log.warning("Stream %s stopped wanting its file, restarting", st.name)
            self._restore_priorities()
            self._find_peers_again()
            return "restarting the download"
        if self._rerequest_lagging_pieces(st, now):
            return "asking again for a slow piece"
        return self._check_peers(st, now)

    def _wants_settled(self, now: float) -> bool:
        """Whether what the stream wants has had time to apply: libtorrent
        applies file priorities in the background, and a warm torrent taken
        over counts as finished until then (as it does for a moment while
        piece priorities change), which is no reason to restart anything."""
        return now - self._wants_changed >= FINISHED_GRACE

    def _rerequest_lagging_pieces(self, st: lt.torrent_status, now: float) -> bool:
        """Buffering stuck on its last piece or two while data comes in fast:
        libtorrent sometimes lets a deadline piece lag (e.g. its peer left).
        Ask for those pieces again, first. True if it did."""
        missing = self._missing_start_pieces()
        if not missing or missing != self._lagging or not st.download_payload_rate:
            self._lagging, self._lagging_since = missing, now
            return False
        if now - self._lagging_since < LAGGING_PIECE_GRACE:
            return False
        log.warning("Stream %s: pieces %s lag, asking again", st.name, missing)
        for piece in missing:
            self.handle.reset_piece_deadline(piece)
            self.handle.set_piece_deadline(piece, 0)
        self._lagging_since = now
        return True

    def _on_error(self, st: lt.torrent_status) -> str:
        """A torrent error pauses the torrent for good: clear it and recheck
        (after a disk error, data on disk may be gone)."""
        kind = "disk error" if st.error_file >= 0 else "error"
        message = f"{kind}: {st.errc.message()}"
        if self._recheck(message):
            return f"{message}, recovering"
        return message

    def _recheck(self, reason: str) -> bool:
        """Check the downloaded data again and carry on downloading, so what's
        missing or damaged on disk is downloaded again. False if it can't
        help: a download's torrent (not ours to touch), or tried too often."""
        if self.shared or self._closed.is_set():
            return False
        with self._health_lock:
            if self._retries >= MAX_RETRIES:
                return False
            if time.monotonic() - self._last_retry < RETRY_EVERY:
                return True  # one was just started: give it time
            self._retries += 1
            self._last_retry = time.monotonic()
            self._rechecking = True
        log.warning("Stream %s: %s; checking the data again", self.name(), reason)
        self.handle.clear_error()
        self.handle.force_recheck()
        self.handle.unset_flags(lt.torrent_flags.auto_managed)
        self.handle.resume()
        return True

    def _restore_priorities(self) -> None:
        """Want the episode (and the preloaded one) again, the part being
        played first."""
        self._apply_file_priorities()
        self._deadline_gen += 1  # readers send theirs again on their next read
        if self._last_read_end:
            self._prioritize(self._last_read_end, self._read_ahead, first_ms=0)
        else:
            self._prioritize_start()
        self._arm_prefetch(force=True)

    def _check_peers(self, st: lt.torrent_status, now: float) -> str:
        """Look for peers again when none sent anything for a while: the
        regular announces are many minutes apart."""
        downloaded = st.total_payload_download  # restarts at 0 on resume
        if st.num_peers and downloaded != self._last_downloaded:
            self._last_downloaded = downloaded
            self._stalled_since = None
            return ""
        self._last_downloaded = downloaded
        if self._stalled_since is None:
            self._stalled_since = now
        if now - self._stalled_since < STALL_GRACE:
            return "" if st.num_peers else "no peers yet"
        if now - self._last_reannounce >= REANNOUNCE_EVERY:
            log.warning("Stream %s gets no data, looking for peers again", st.name)
            self._last_reannounce = now
            self._find_peers_again()
        if st.num_peers:
            return "peers send no data, looking for more"
        return "no peers, looking for more"

    def prebuffer_status(self) -> tuple[int, int, bool]:
        """Progress on what the player needs before it can start: the beginning
        of the file plus its end (where the index usually is).

        Returns (bytes downloaded, bytes needed, ready). Counts partly
        downloaded pieces too, since pieces of big releases can be 16 MB.
        """
        video, start_offset = self.file, self._start_offset
        if video is None:
            return 0, 0, False
        try:
            return self._prebuffer_status(video, start_offset)
        except RuntimeError:  # closed meanwhile
            return 0, 0, False

    def _prebuffer_status(
        self, video: VideoFile, start_offset: int
    ) -> tuple[int, int, bool]:
        info = self._torrent_info()
        pieces = self._start_pieces(video, start_offset)
        needed = sum(info.piece_size(piece) for piece in pieces)
        missing = {piece for piece in pieces if not self.handle.have_piece(piece)}
        done = needed - sum(info.piece_size(piece) for piece in missing)
        queue = self.handle.get_download_queue() if missing else []
        for entry in queue:
            if entry["piece_index"] in missing:
                # block state 2 = writing, 3 = finished; otherwise partial bytes
                done += sum(
                    b["block_size"] if b["state"] >= 2 else b["bytes_progress"]
                    for b in entry["blocks"]
                )
        if self.file is not video:  # select() ran meanwhile: out of date
            return 0, 0, False
        if not missing:
            self._end_startup(video)
        # A missing start piece whose blocks are all requested may wait on a
        # slow peer. Nothing to do about it here: libtorrent asks its fastest
        # peers for those blocks too, once the piece is late by about the time
        # a piece takes, counted from when the deadline was set.
        # reset_piece_deadline + set_piece_deadline starts that count again,
        # so asking again every few seconds keeps the piece stuck for good
        # (measured: start in 60 s instead of 9 s).
        return done, needed, not missing

    def _start_pieces(
        self, video: VideoFile | None = None, start_offset: int | None = None
    ) -> set[int]:
        """Pieces needed before playback (see prebuffer_status), of `video`
        (by default the selected file)."""
        video = video or self.file
        if start_offset is None:
            start_offset = self._start_offset
        tail = max(0, video.size - TAIL_SIZE)
        pieces = set(self._piece_range(0, self._prebuffer, video))
        pieces |= set(self._piece_range(start_offset, self._prebuffer, video))
        pieces |= set(self._piece_range(tail, TAIL_SIZE, video))
        return pieces

    def _missing_start_pieces(self) -> set[int]:
        return {p for p in self._start_pieces() if not self.handle.have_piece(p)}

    def _piece_range(
        self, offset: int, length: int, video: VideoFile | None = None
    ) -> range:
        """Pieces covering bytes [offset, offset+length) of `video` (by
        default the selected file)."""
        return piece_range(self._torrent_info(), video or self.file, offset, length)

    def _prioritize(
        self,
        offset: int,
        length: int,
        first_ms: int = 100,
        video: VideoFile | None = None,
    ) -> None:
        """Give the pieces covering [offset, offset+length) of `video` (by
        default the selected file) increasing deadlines."""
        current = self.file
        if current is None or self._closed.is_set():
            return
        video = video or current
        if video.index not in (current.index, self._prefetched):
            # A deadline makes libtorrent want the piece even in a priority-0
            # file, whose data would then go to ".parts" (see
            # _apply_file_priorities): e.g. a read of the previous episode
            return
        pieces = self._piece_range(offset, length, video)
        self._set_deadlines(pieces, first_ms, DEADLINE_STEP_MS)

    def _set_deadlines(self, pieces: Iterable[int], first_ms: int, step: int) -> None:
        # (libtorrent ignores pieces it already has: no need to ask have_piece
        # first, a blocking call per piece)
        for i, piece in enumerate(pieces):
            self.handle.set_piece_deadline(piece, first_ms + i * step)

    def _torrent_info(self) -> lt.torrent_info:
        with self._lock:
            if self._info is None:
                info = self.handle.torrent_file()
                if info is None:  # (RuntimeError, like a closed stream's handle)
                    raise RuntimeError("The torrent's metadata isn't here yet")
                self._info = info
                self._save_metadata(info)
            return self._info

    def _save_metadata(self, info: lt.torrent_info) -> None:
        if self.shared or self._meta_path.is_file():
            return  # (no .meta folder in the download folder)
        try:
            data = lt.bencode(lt.create_torrent(info).generate())
            self._meta_path.parent.mkdir(parents=True, exist_ok=True)
            self._meta_path.write_bytes(data)
        except (OSError, RuntimeError):
            pass  # only an optimization for the stream cache

    # ── Status and shutdown ───────────────────────────────────────────────────

    def stats(self) -> dict[str, float]:
        video = self.file  # (select() may change it meanwhile, on another thread)
        downloaded = 0.0
        try:
            st = self.handle.status()
            if video is not None:
                done = self.handle.file_progress(lt.torrent_handle.piece_granularity)
                downloaded = done[video.index] / max(1, video.size) * 100
        except RuntimeError:  # closed meanwhile
            return {"speed_mb": 0.0, "peers": 0, "seeds": 0, "downloaded_pct": 0.0}
        return {
            "speed_mb": st.download_rate / 1024 / 1024,
            "peers": st.num_peers,
            "seeds": st.num_seeds,
            "downloaded_pct": downloaded,
        }

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self, delete_files: bool = True) -> None:
        """Stop streaming and (by default) delete the downloaded data."""
        if self._closed.is_set():
            return
        self._closed.set()
        if self._on_close is not None:
            # A download being watched: it carries on without the stream
            try:
                self.handle.clear_piece_deadlines()
            except RuntimeError:
                pass
            self._on_close()
            return
        try:
            if delete_files:
                self._session.remove_torrent(self.handle, lt.options_t.delete_files)
            else:
                self._session.remove_torrent(self.handle)
            note_removed(self.info_hash, self.handle)
        except RuntimeError:
            pass
        if delete_files:
            self._meta_path.unlink(missing_ok=True)
