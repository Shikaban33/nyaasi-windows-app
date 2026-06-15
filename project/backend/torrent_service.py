from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

import libtorrent as lt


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
    removed: bool = False
    name: str = "Unknown"


def _create_session(active_downloads: int = 3) -> lt.session:
    settings = {
        "connections_limit": 200,
        "connection_speed": 50,
        "max_pex_peers": 50,
        "num_want": 100,
        "unchoke_slots_limit": 20,
        "cache_size": 1024,
        "cache_expiry": 60,
        "request_timeout": 20,
        "peer_timeout": 20,
        "stop_tracker_timeout": 1,
        "auto_scrape_interval": 1200,
        "auto_scrape_min_interval": 300,
        "download_rate_limit": 0,
        "upload_rate_limit": 0,
        "active_downloads": max(1, active_downloads),
        "active_seeds": 1,
        "active_limit": max(20, active_downloads + 2),
        "dont_count_slow_torrents": True,
    }
    ses = lt.session(settings)
    try:
        ses.listen_on(0, 0)
    except Exception:
        pass
    try:
        ses.add_dht_router("router.utorrent.com", 6881)
        ses.add_dht_router("dht.transmissionbt.com", 6881)
        ses.add_dht_router("router.bitcomet.com", 6881)
        ses.start_dht()
    except Exception:
        pass
    return ses


class TorrentService:
    def __init__(self, active_downloads: int = 3) -> None:
        self._lock = threading.RLock()
        self._session = _create_session(active_downloads)
        self._entries: dict[str, TorrentEntry] = {}

    def add_magnet(self, magnet: str, save_path: str) -> str:
        os.makedirs(save_path, exist_ok=True)

        with self._lock:
            torrent_id = uuid.uuid4().hex
            params = {
                "save_path": save_path,
                "storage_mode": lt.storage_mode_t.storage_mode_sparse,
            }
            handle = lt.add_magnet_uri(self._session, magnet, params)

            try:
                handle.set_sequential_download(False)
            except Exception:
                pass

            for tracker in (
                "udp://tracker.opentrackr.org:1337/announce",
                "udp://open.stealth.si:80/announce",
            ):
                try:
                    handle.add_tracker({"url": tracker})
                except Exception:
                    pass

            entry = TorrentEntry(
                torrent_id=torrent_id,
                magnet=magnet,
                save_path=save_path,
                handle=handle,
                created_at=time.monotonic(),
            )
            self._entries[torrent_id] = entry
            return torrent_id

    def cancel(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._get_entry(torrent_id)
            entry.cancelled = True
            try:
                entry.handle.pause()
            except Exception:
                pass

    def remove(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._get_entry(torrent_id)
            if entry.removed:
                return
            try:
                entry.handle.pause()
            except Exception:
                pass
            try:
                self._session.remove_torrent(entry.handle)
            except Exception:
                pass
            entry.removed = True
            self._entries.pop(torrent_id, None)

    def mark_complete(self, torrent_id: str) -> None:
        with self._lock:
            entry = self._get_entry(torrent_id)
            entry.completed = True

    def has_metadata(self, torrent_id: str) -> bool:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                return bool(entry.handle.has_metadata())
            except Exception as exc:
                self._map_handle_error(entry, exc)

    def metadata(self, torrent_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                info = entry.handle.torrent_file()
                entry.name = info.name() or entry.name
                return {
                    "name": entry.name,
                    "total_size": info.total_size(),
                    "save_path": entry.save_path,
                }
            except Exception as exc:
                self._map_handle_error(entry, exc)

    def status(self, torrent_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._get_entry(torrent_id)
            self._raise_if_cancelled(entry)
            try:
                st = entry.handle.status()
                try:
                    name = entry.handle.name() or entry.name
                    entry.name = name
                except Exception:
                    name = entry.name

                total_size = 0
                try:
                    if entry.handle.has_metadata():
                        total_size = entry.handle.torrent_file().total_size()
                except Exception:
                    total_size = 0

                return {
                    "name": name,
                    "progress": max(0.0, min(100.0, st.progress * 100.0)),
                    "download_rate": st.download_rate,
                    "total_done": st.total_done,
                    "num_peers": st.num_peers,
                    "state": st.state,
                    "is_seeding": bool(getattr(st, "is_seeding", False)),
                    "total_size": total_size,
                    "save_path": entry.save_path,
                }
            except Exception as exc:
                self._map_handle_error(entry, exc)

    def result_path(self, torrent_id: str) -> str:
        with self._lock:
            entry = self._get_entry(torrent_id)
            name = entry.name or "Unknown"
            return os.path.join(entry.save_path, name)

    def set_active_downloads(self, count: int) -> None:
        with self._lock:
            try:
                count = max(1, count)
                self._session.set_settings(
                    {"active_downloads": count, "active_limit": max(20, count + 2)}
                )
            except Exception:
                pass

    def shutdown(self) -> None:
        with self._lock:
            for torrent_id in list(self._entries.keys()):
                try:
                    self.cancel(torrent_id)
                except Exception:
                    pass
            for torrent_id in list(self._entries.keys()):
                try:
                    self.remove(torrent_id)
                except Exception:
                    pass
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
            raise DownloadCancelledError("Download cancelled by user")
        raise exc
