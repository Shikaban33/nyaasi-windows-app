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

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePath

import libtorrent as lt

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
TAIL_SIZE = 4 * MB  # players read the end first (MKV cues, MP4 index)
PREBUFFER = 5 * MB  # default: start of the file needed before playback starts
# Saved torrent metadata, so cached episodes can be replayed without peers
METADATA_DIR_NAME = ".meta"
POLL_INTERVAL = 0.05  # seconds between "is the piece here yet?" checks
DEADLINE_REFRESH = 2.0  # seconds before re-sending deadlines while waiting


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


class StreamSession:
    """One torrent being streamed. Thread-safe: read() runs on server threads."""

    def __init__(
        self,
        session: lt.session,
        magnet: str,
        save_dir: str,
        prebuffer: int = PREBUFFER,
        read_ahead_seconds: int = 60,
    ) -> None:
        """`prebuffer` is how many bytes must be downloaded before playback
        starts; a bigger buffer starts later but stutters less.
        `read_ahead_seconds` is how much video to fetch ahead of the play
        position once the duration is known (see set_duration)."""
        os.makedirs(save_dir, exist_ok=True)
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
        # Watched before (stream cache): reuse the saved metadata, so libtorrent
        # checks the data already on disk at once, even with no peers online
        self._meta_path = (
            Path(save_dir) / METADATA_DIR_NAME / f"{params.info_hashes.v1}.torrent"
        )
        if self._meta_path.is_file():
            try:
                params.ti = lt.torrent_info(str(self._meta_path))
            except RuntimeError:  # corrupt: fetch it from peers again
                self._meta_path.unlink(missing_ok=True)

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
        # Raises RuntimeError if this torrent is already in the session
        self.handle = session.add_torrent(params)

    # ── Metadata and file selection ───────────────────────────────────────────

    def has_metadata(self) -> bool:
        return bool(self.handle.status().has_metadata)

    def name(self) -> str:
        return self.handle.status().name or "Unknown"

    def video_files(self) -> list[VideoFile]:
        """Video files in the torrent, sorted by path. Requires metadata."""
        info = self._torrent_info()
        files = info.files()
        videos = [
            VideoFile(i, files.file_path(i), files.file_size(i))
            for i in range(files.num_files())
            if PurePath(files.file_path(i)).suffix.lower() in VIDEO_EXTENSIONS
        ]
        if self.file is None:
            # Nothing chosen yet: don't download anything in the meantime
            self.handle.prioritize_files([0] * files.num_files())
        return sorted(videos, key=lambda v: v.path.lower())

    def select(self, video: VideoFile, start_fraction: float = 0.0) -> None:
        """Start streaming `video` (or switch to it); other files are skipped.

        `start_fraction` (0-1) is roughly where playback will start, e.g. when
        resuming; that part is downloaded before playback too.
        """
        self.handle.clear_piece_deadlines()  # drop the previous file's urgent pieces
        self._last_read_end = 0
        num_files = self._torrent_info().files().num_files()
        priorities = [0] * num_files
        priorities[video.index] = 7
        self.handle.prioritize_files(priorities)
        self.file = video
        # Back off a little: the resume estimate (time / duration) is rough
        estimate = int(video.size * min(max(start_fraction, 0.0), 1.0))
        self._start_offset = max(0, estimate - self._prebuffer // 2)
        self._prioritize(max(0, video.size - TAIL_SIZE), TAIL_SIZE, first_ms=0)
        self._prioritize(0, max(self._prebuffer, self._read_ahead))
        if self._start_offset:
            self._prioritize(self._start_offset, self._prebuffer)

    # ── Reading ───────────────────────────────────────────────────────────────

    def read(self, offset: int, length: int) -> bytes:
        """Return up to `length` bytes at `offset`, waiting for them to download.

        May return fewer bytes than asked (never more than to the end of the
        current piece), so the caller can send data as soon as it arrives.
        """
        video = self.file
        if video is None:
            raise StreamClosedError("No file selected")
        length = min(length, video.size - offset)
        if length <= 0:
            return b""

        info = self._torrent_info()
        request = info.map_file(video.index, offset, 1)
        piece, start = request.piece, request.start
        length = min(length, info.piece_size(piece) - start)

        try:
            expected_end = self._last_read_end + self._read_ahead
            if not (self._last_read_end <= offset <= expected_end):
                # The player jumped (seek, or reading the file's index): drop the
                # old deadlines so they don't compete with what is needed now.
                self.handle.clear_piece_deadlines()
            self._prioritize(offset, self._read_ahead)
            last_refresh = time.monotonic()
            while not self.handle.have_piece(piece):
                if self._closed.is_set():
                    raise StreamClosedError("Stream closed")
                if time.monotonic() - last_refresh > DEADLINE_REFRESH:
                    self._prioritize(offset, self._read_ahead)
                    last_refresh = time.monotonic()
                time.sleep(POLL_INTERVAL)
        except RuntimeError as exc:
            # "invalid torrent handle": the stream was closed while we waited
            raise StreamClosedError("Stream closed") from exc

        data = self._read_from_disk(video, offset, length)
        self._last_read_end = offset + len(data)
        return data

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
            time.sleep(POLL_INTERVAL)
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

    def read_ahead_bytes(self) -> int:
        return self._read_ahead

    def prebuffer_status(self) -> tuple[int, int, bool]:
        """Progress on what the player needs before it can start: the beginning
        of the file plus its end (where the index usually is).

        Returns (bytes downloaded, bytes needed, ready). Counts partly
        downloaded pieces too, since pieces of big releases can be 16 MB.
        """
        video = self.file
        if video is None:
            return 0, 0, False
        info = self._torrent_info()
        pieces = set(self._piece_range(0, self._prebuffer))
        pieces |= set(self._piece_range(self._start_offset, self._prebuffer))
        pieces |= set(self._piece_range(max(0, video.size - TAIL_SIZE), TAIL_SIZE))
        needed = sum(info.piece_size(piece) for piece in pieces)
        missing = {piece for piece in pieces if not self.handle.have_piece(piece)}
        done = needed - sum(info.piece_size(piece) for piece in missing)
        for entry in self.handle.get_download_queue():
            if entry["piece_index"] in missing:
                # block state 2 = writing, 3 = finished; otherwise partial bytes
                done += sum(
                    b["block_size"] if b["state"] >= 2 else b["bytes_progress"]
                    for b in entry["blocks"]
                )
        return done, needed, not missing

    def _piece_range(self, offset: int, length: int) -> range:
        """Pieces covering bytes [offset, offset+length) of the selected file."""
        video = self.file
        end = min(offset + length, video.size) - 1
        if end < offset:
            return range(0)
        info = self._torrent_info()
        first = info.map_file(video.index, offset, 1).piece
        last = info.map_file(video.index, end, 1).piece
        return range(first, last + 1)

    def _prioritize(self, offset: int, length: int, first_ms: int = 100) -> None:
        """Give the pieces covering [offset, offset+length) increasing deadlines."""
        if self.file is None or self._closed.is_set():
            return
        for i, piece in enumerate(self._piece_range(offset, length)):
            if not self.handle.have_piece(piece):
                self.handle.set_piece_deadline(piece, first_ms + i * 50)

    def _torrent_info(self) -> lt.torrent_info:
        with self._lock:
            if self._info is None:
                self._info = self.handle.torrent_file()
                self._save_metadata(self._info)
            return self._info

    def _save_metadata(self, info: lt.torrent_info) -> None:
        if self._meta_path.is_file():
            return
        try:
            data = lt.bencode(lt.create_torrent(info).generate())
            self._meta_path.parent.mkdir(parents=True, exist_ok=True)
            self._meta_path.write_bytes(data)
        except (OSError, RuntimeError):
            pass  # only an optimization for the stream cache

    # ── Status and shutdown ───────────────────────────────────────────────────

    def stats(self) -> dict[str, float]:
        st = self.handle.status()
        downloaded = 0.0
        if self.file is not None:
            done = self.handle.file_progress(lt.torrent_handle.piece_granularity)
            downloaded = done[self.file.index] / max(1, self.file.size) * 100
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
        try:
            if delete_files:
                self._session.remove_torrent(self.handle, lt.options_t.delete_files)
            else:
                self._session.remove_torrent(self.handle)
        except RuntimeError:
            pass
        if delete_files:
            self._meta_path.unlink(missing_ok=True)
