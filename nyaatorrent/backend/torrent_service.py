from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import libtorrent as lt

# Resume data of unfinished downloads (one file per torrent), written when the
# app closes: next time a download continues at once, without rechecking its
# files or fetching its metadata again, and with the peers it knew
RESUME_DIR = Path.home() / ".nyaatorrent_resume"
RESUME_SAVE_TIMEOUT = 5.0  # seconds to wait for libtorrent at shutdown

# Public trackers added to every torrent so we find more peers. Dead ones are
# harmless: libtorrent just skips them.
EXTRA_TRACKERS = (
    "http://nyaa.tracker.wf:7777/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://explodie.org:6969/announce",
)

DHT_BOOTSTRAP_NODES = ",".join(
    (
        "dht.libtorrent.org:25401",
        "router.bittorrent.com:6881",
        "router.utorrent.com:6881",
        "dht.transmissionbt.com:6881",
        "router.bitcomet.com:6881",
    )
)


class DownloadCancelledError(Exception):
    pass


class TorrentNotFoundError(Exception):
    pass


@dataclass
class TorrentEntry:
    torrent_id: str
    magnet: str
    save_path: str
    handle: Any
    created_at: float
    cancelled: bool = False
    completed: bool = False
    name: str = "Unknown"
    total_size: int = 0
    watchers: int = 0  # streams playing it while it downloads (see borrow)
    resume_saved: bool = False  # resume data written (app closing)


ADD_RETRIES = 15  # x ADD_RETRY_DELAY: how long to wait for a warm torrent to go
ADD_RETRY_DELAY = 0.2
# torrent_status::query_name (the Python binding doesn't export it)
STATUS_QUERY_NAME = 64


def _hash_key(info_hashes: Any) -> str:
    """File name key of a torrent: its v1 info hash (what nyaa magnets carry),
    else its v2 one."""
    return str(info_hashes.v1 if info_hashes.has_v1() else info_hashes.v2)


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _active_limits(active_downloads: int) -> dict[str, int]:
    count = max(1, active_downloads)
    return {"active_downloads": count, "active_limit": max(20, count + 2)}


def _create_session(active_downloads: int = 3) -> lt.session:
    settings = {
        "connections_limit": 200,
        "connection_speed": 50,
        "max_pex_peers": 50,
        "unchoke_slots_limit": 20,
        "request_timeout": 20,
        # Peer lists from public trackers are full of dead addresses: give up
        # on a silent one after 7s (default 15) so the connection attempt
        # goes to the next candidate sooner.
        "peer_connect_timeout": 7,
        # Retry a peer that failed after 10s x its fail count (default 60s),
        # and give up on it only after 5 failures (default 3). Small swarms
        # (anime episodes) often have just a few seeds, which refuse us now
        # and then (full); with the defaults such a seed is gone for minutes,
        # or for good. The streaming engine's "reconnect known peers" toggles
        # max_failcount relative to this value.
        "min_reconnect_time": 10,
        "max_failcount": 5,
        # Hash with 2 threads (default 1): a restarted download without
        # resume data rechecks its files, and fast downloads hash a lot
        "hashing_threads": 2,
        # Ask every tracker for peers, not just the first one that answers
        "announce_to_all_trackers": True,
        "announce_to_all_tiers": True,
        "stop_tracker_timeout": 1,
        "auto_scrape_interval": 1200,
        "auto_scrape_min_interval": 300,
        "download_rate_limit": 0,
        "upload_rate_limit": 0,
        "active_seeds": 1,
        "dont_count_slow_torrents": True,
        # Streams want only a few pieces at a time, so they are often briefly
        # "finished". By default libtorrent then drops every seed and tells the
        # rest it's upload-only, so picking the next episode found no peers.
        "close_redundant_connections": False,
        "enable_dht": True,
        # Privacy: don't announce what you download/watch to everyone on the
        # local network (LSD), and don't open ports on the router by itself
        "enable_lsd": False,
        "enable_upnp": False,
        "enable_natpmp": False,
        "dht_bootstrap_nodes": DHT_BOOTSTRAP_NODES,
        **_active_limits(active_downloads),
    }
    return lt.session(settings)


class TorrentService:
    def __init__(
        self, active_downloads: int = 3, resume_dir: str | Path | None = None
    ) -> None:
        self._lock = threading.RLock()
        self._session = _create_session(active_downloads)
        self._entries: dict[str, TorrentEntry] = {}
        self._resume_dir = Path(resume_dir) if resume_dir else RESUME_DIR

    @property
    def session(self) -> lt.session:
        """The shared libtorrent session (also used for streaming)."""
        return self._session

    def add_magnet(self, magnet: str, save_path: str, paused: bool = False) -> str:
        """Add a download. paused: added paused and outside libtorrent's queue
        (as set_paused(True) does), so it never connects before that."""
        os.makedirs(save_path, exist_ok=True)

        params = lt.parse_magnet_uri(magnet)
        resumed = self._load_resume(params, save_path)
        if resumed is not None:
            # Keep the peers in the magnet (x.pe) as well
            resumed.peers = list(resumed.peers) + [
                p for p in params.peers if p not in resumed.peers
            ]
            resumed.trackers = list(resumed.trackers) + [
                t for t in params.trackers if t not in resumed.trackers
            ]
            params = resumed
        params.save_path = save_path
        params.storage_mode = lt.storage_mode_t.storage_mode_sparse
        params.trackers = list(params.trackers) + [
            t for t in EXTRA_TRACKERS if t not in params.trackers
        ]
        # Resume data carries the flags the torrent had when saved (paused
        # ones too): start from the defaults (auto managed, so libtorrent's
        # queue starts it) whichever way it was added.
        # duplicate_is_error: libtorrent 2.0 otherwise hands back the handle
        # of a torrent already in the session (one being streamed, or
        # downloaded twice): the download would then use its folder, and
        # removing or cancelling it (deleting files) would pull it from under
        # the other one
        params.flags = lt.torrent_flags.default_flags | (
            lt.torrent_flags.duplicate_is_error
        )
        if paused:
            params.flags &= ~lt.torrent_flags.auto_managed

        handle = self._add_when_free(params)
        with self._lock:
            torrent_id = uuid.uuid4().hex
            self._entries[torrent_id] = TorrentEntry(
                torrent_id=torrent_id,
                magnet=magnet,
                save_path=save_path,
                handle=handle,
                created_at=time.monotonic(),
                name=(params.ti.name() if params.ti else params.name) or "Unknown",
            )
            return torrent_id

    # ── Resume data ───────────────────────────────────────────────────────────

    def _resume_file(self, key: str) -> Path:
        return self._resume_dir / f"{key}.resume"

    def _load_resume(
        self, magnet_params: lt.add_torrent_params, save_path: str
    ) -> lt.add_torrent_params | None:
        """The saved resume data of this torrent in this folder, or None."""
        try:
            key = _hash_key(magnet_params.info_hashes)
            data = self._resume_file(key).read_bytes()
        except (OSError, RuntimeError):
            return None
        try:
            params = lt.read_resume_data(data)
        except RuntimeError:
            return None
        # A copy elsewhere, or a broken file: download as usual (libtorrent
        # checks what's on disk)
        if _hash_key(params.info_hashes) != key or not _same_path(
            params.save_path, save_path
        ):
            return None
        return params

    def _drop_resume(self, entry: TorrentEntry) -> None:
        try:
            self._resume_file(_hash_key(entry.handle.info_hashes())).unlink(
                missing_ok=True
            )
        except (OSError, RuntimeError):
            pass

    def save_resume_data(self, timeout: float = RESUME_SAVE_TIMEOUT) -> None:
        """Write the resume data of every unfinished download that has its
        metadata (call when the app closes, before stopping the downloads).
        Waits up to `timeout` seconds for libtorrent."""
        with self._lock:
            self._resume_attempted = True
            pending: dict[str, TorrentEntry] = {}
            # Nothing else reads the session's alerts: drop the old ones so
            # a full queue can't lose ours
            self._session.pop_alerts()
            for entry in self._entries.values():
                if entry.cancelled or entry.completed or entry.resume_saved:
                    continue
                try:
                    if not entry.handle.is_valid():
                        continue
                    if not entry.handle.status(0).has_metadata:
                        continue
                    entry.handle.save_resume_data(
                        lt.save_resume_flags_t.save_info_dict
                        | lt.save_resume_flags_t.flush_disk_cache
                    )
                    pending[_hash_key(entry.handle.info_hashes())] = entry
                except RuntimeError:
                    continue
            if not pending:
                return
            try:
                self._resume_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                return
            deadline = time.monotonic() + timeout
            while pending and time.monotonic() < deadline:
                wait_ms = max(1, int((deadline - time.monotonic()) * 1000))
                if self._session.wait_for_alert(min(wait_ms, 500)) is None:
                    continue
                for alert in self._session.pop_alerts():
                    if isinstance(alert, lt.save_resume_data_alert):
                        key = _hash_key(alert.params.info_hashes)
                        entry = pending.pop(key, None)
                        if entry is not None:
                            self._write_resume(key, alert.params)
                            entry.resume_saved = True
                    elif isinstance(alert, lt.save_resume_data_failed_alert):
                        try:
                            pending.pop(_hash_key(alert.handle.info_hashes()), None)
                        except RuntimeError:
                            pass

    def _write_resume(self, key: str, params: lt.add_torrent_params) -> None:
        target = self._resume_file(key)
        tmp = target.with_suffix(".tmp")
        try:
            tmp.write_bytes(lt.write_resume_data_buf(params))
            os.replace(tmp, target)
        except (OSError, RuntimeError):
            pass

    def _add_when_free(self, params: lt.add_torrent_params) -> lt.torrent_handle:
        """Add the torrent. A warm one (see streaming.warmup) is removed just
        before a download starts, and libtorrent removes it in the background:
        wait a moment for that. Raises RuntimeError if it stays (e.g. it is
        being streamed)."""
        for _ in range(ADD_RETRIES):
            try:
                return self._session.add_torrent(params)
            except RuntimeError:
                time.sleep(ADD_RETRY_DELAY)
        try:
            return self._session.add_torrent(params)
        except RuntimeError as exc:
            raise RuntimeError("Torrent already in use (stop watching it)") from exc

    def cancel(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._get_entry(torrent_id)
            entry.cancelled = True
            try:
                entry.handle.pause()
            except Exception:
                pass

    def borrow(self, magnet: str) -> tuple[str, lt.torrent_handle, str] | None:
        """The running download of `magnet`, to watch it while it downloads:
        (torrent id, handle, save folder), or None. Call give_back(torrent id)
        when done; until then a finished download stays in the session."""
        try:
            wanted = str(lt.parse_magnet_uri(magnet).info_hashes.v1)
        except RuntimeError:
            return None
        with self._lock:
            for entry in self._entries.values():
                if entry.cancelled or entry.completed:
                    continue
                try:
                    if (
                        entry.handle.is_valid()
                        and str(entry.handle.info_hashes().v1) == wanted
                    ):
                        entry.watchers += 1
                        return entry.torrent_id, entry.handle, entry.save_path
                except RuntimeError:
                    continue
        return None

    def give_back(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._entries.get(torrent_id)
            if entry is not None:
                entry.watchers = max(0, entry.watchers - 1)

    def is_watched(self, torrent_id: str) -> bool:
        with self._lock:
            entry = self._entries.get(torrent_id)
            return entry is not None and entry.watchers > 0

    def set_paused(self, torrent_id: str, paused: bool) -> None:
        """Pause or resume a download. Paused, it leaves libtorrent's queue
        (which would otherwise start it again); resumed, it rejoins it."""
        with self._lock:
            entry = self._get_entry(torrent_id)
            try:
                if paused:
                    entry.handle.unset_flags(lt.torrent_flags.auto_managed)
                    entry.handle.pause()
                else:
                    # libtorrent 2.0 may count 0 known peers worth trying
                    # after a pause or recheck, and then never retries them;
                    # any max_failcount change makes it recount
                    failcount = self._session.get_settings()["max_failcount"]
                    self._session.apply_settings({"max_failcount": failcount + 1})
                    self._session.apply_settings({"max_failcount": failcount})
                    entry.handle.set_flags(lt.torrent_flags.auto_managed)
                    entry.handle.resume()
                    # Ask trackers and the DHT for peers again right away
                    entry.handle.force_reannounce()
                    entry.handle.force_dht_announce()
            except RuntimeError as exc:
                self._map_handle_error(entry, exc)

    def remove(self, torrent_id: str, delete_files: bool = False) -> None:
        """Remove a torrent from the session.

        With delete_files=True libtorrent deletes only the files that belong to
        this torrent, so unrelated files in the download folder are never touched.
        """
        with self._lock:
            entry = self._entries.pop(torrent_id, None)
            if entry is None:
                return
            if delete_files:
                self._drop_resume(entry)
            try:
                if delete_files:
                    self._session.remove_torrent(
                        entry.handle, lt.options_t.delete_files
                    )
                else:
                    self._session.remove_torrent(entry.handle)
            except Exception:
                pass

    def mark_complete(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._get_entry(torrent_id)
            entry.completed = True
            self._drop_resume(entry)

    def has_metadata(self, torrent_id: str) -> bool:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                return bool(entry.handle.status(0).has_metadata)
            except Exception as exc:
                self._map_handle_error(entry, exc)

    def metadata(self, torrent_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                info = entry.handle.torrent_file()
                entry.name = info.name() or entry.name
                entry.total_size = info.total_size()
                return {
                    "name": entry.name,
                    "total_size": entry.total_size,
                    "save_path": entry.save_path,
                }
            except Exception as exc:
                self._map_handle_error(entry, exc)

    def status(self, torrent_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                # Only the cheap fields (+ name), not the piece bitfields and
                # availability the default query builds: polled twice a second
                st = entry.handle.status(STATUS_QUERY_NAME)
            except Exception as exc:
                self._map_handle_error(entry, exc)

            if st.name:
                entry.name = st.name
            return {
                # A file or disk error (folder deleted or moved, disk full,
                # no permission): libtorrent stops the torrent until resumed
                "error": st.errc.message() if st.errc.value() else "",
                "name": entry.name,
                "progress": max(0.0, min(100.0, st.progress * 100.0)),
                "download_rate": st.download_rate,
                "total_done": st.total_done,
                "num_peers": st.num_peers,
                "state": st.state,
                "is_finished": bool(st.is_finished),
                # Cached from metadata(): torrent_file() copies the whole torrent
                # info, which is too expensive to do on every status poll.
                "total_size": entry.total_size,
                "save_path": entry.save_path,
            }

    def result_path(self, torrent_id: str) -> str:
        with self._lock:
            entry = self._get_entry(torrent_id)
            return os.path.join(entry.save_path, entry.name or "Unknown")

    def set_active_downloads(self, count: int) -> None:
        with self._lock:
            try:
                self._session.apply_settings(_active_limits(count))
            except Exception:
                pass

    def shutdown(self) -> None:
        """Stop everything. Unfinished downloads keep their files and resume
        data (they continue next time, see gui.settings.load_downloads)."""
        with self._lock:
            # TaskManager.shutdown saves first; don't wait for libtorrent twice
            if not getattr(self, "_resume_attempted", False):
                self.save_resume_data()
            for torrent_id in list(self._entries):
                self.remove(torrent_id)
            try:
                self._session.pause()
            except Exception:
                pass

    def _get_entry(self, torrent_id: str) -> TorrentEntry:
        entry = self._entries.get(torrent_id)
        if not entry:
            raise TorrentNotFoundError(f"Torrent not found: {torrent_id}")
        return entry

    def _raise_if_cancelled(self, entry: TorrentEntry) -> None:
        if entry.cancelled:
            raise DownloadCancelledError("Download cancelled by user")

    def _map_handle_error(self, entry: TorrentEntry, exc: Exception):
        if entry.cancelled or "invalid torrent handle" in str(exc).lower():
            raise DownloadCancelledError("Download cancelled by user") from exc
        raise exc
