import os
import threading
import time

import libtorrent as lt


def _create_optimized_session():
    """Create an optimized libtorrent session for maximum download speed."""
    settings = {
        "connections_limit": 200,
        "connection_speed": 50,
        "max_pex_peers": 50,
        "num_want": 100,
        "unchoke_slots_limit": 20,
        "cache_size": 1024,
        "cache_expiry": 60,
        "request_timeout": 30,
        "peer_timeout": 30,
        "enable_dht": True,
        "enable_lsd": True,
        "enable_upnp": True,
        "enable_natpmp": True,
        "download_rate_limit": 0,
        "upload_rate_limit": 0,
    }

    ses = lt.session(settings)
    try:
        ses.listen_on(0, 0)
    except Exception:
        pass
    ses.add_dht_router("router.utorrent.com", 6881)
    ses.add_dht_router("dht.transmissionbt.com", 6881)
    ses.add_dht_router("router.bitcomet.com", 6881)
    return ses


class DownloadManager:
    """Manages a single torrent download with cancellation support."""

    def __init__(self):
        self._cancelled = False
        self._session = None
        self._handle = None
        self._lock = threading.Lock()
        self._cleanup_done = False
        self._torrent_removed = False

    def is_cancelled(self):
        """Check if download was cancelled."""
        with self._lock:
            return self._cancelled

    def cancel(self):
        """Cancel the download."""
        with self._lock:
            self._cancelled = True

    def _cleanup(self):
        """Internal cleanup — must be called from the worker thread."""
        with self._lock:
            if self._cleanup_done:
                return
            self._cleanup_done = True
            if self._session and self._handle and not self._torrent_removed:
                try:
                    self._session.remove_torrent(self._handle)
                except Exception:
                    pass
            self._session = None
            self._handle = None

    def _safe_handle_call(self, method_name, default=None):
        """Safely call a method on the handle, handling cancellation."""
        try:
            if self._handle is None:
                return default
            method = getattr(self._handle, method_name)
            return method()
        except (RuntimeError, Exception):
            raise DownloadCancelledError("Download cancelled by user")

    def download(
        self,
        magnet_link: str,
        save_path: str,
        timeout: int = 300,
        progress_callback=None,
    ) -> str:
        """Download a torrent by magnet link with progress tracking."""
        try:
            os.makedirs(save_path, exist_ok=True)
            self._session = _create_optimized_session()

            params = {
                "save_path": save_path,
                "storage_mode": lt.storage_mode_t.storage_mode_sparse,
            }

            self._handle = lt.add_magnet_uri(self._session, magnet_link, params)

            extra_trackers = [
                "udp://tracker.opentrackr.org:1337/announce",
                "udp://open.stealth.si:80/announce",
            ]
            for tracker in extra_trackers:
                try:
                    self._handle.add_tracker({"url": tracker})
                except Exception:
                    pass

            start_time = time.time()
            while True:
                if self.is_cancelled():
                    raise DownloadCancelledError("Download cancelled by user")

                try:
                    has_meta = self._handle.has_metadata()
                    if has_meta:
                        break
                except RuntimeError:
                    raise DownloadCancelledError("Download cancelled by user")

                if time.time() - start_time > timeout:
                    raise TimeoutError("Metadata timeout")
                if progress_callback:
                    try:
                        name = self._handle.name()
                    except RuntimeError:
                        name = "Unknown"
                    progress_callback({"status": "fetching_metadata", "name": name})
                time.sleep(0.5)

            try:
                total_size = self._handle.torrent_file().total_size()
            except RuntimeError:
                raise DownloadCancelledError("Download cancelled by user")

            while True:
                if self.is_cancelled():
                    raise DownloadCancelledError("Download cancelled by user")

                try:
                    status = self._handle.status()
                    if status.state == lt.torrent_status.seeding:
                        break
                except RuntimeError:
                    raise DownloadCancelledError("Download cancelled by user")

                progress = status.progress * 100
                speed_mbps = status.download_rate / 1024 / 1024
                downloaded = status.total_done
                peers = status.num_peers

                if status.download_rate > 0:
                    eta_seconds = (total_size - downloaded) / status.download_rate
                    eta = f"{int(eta_seconds // 60)}m {int(eta_seconds % 60)}s"
                else:
                    eta = "∞"

                if progress_callback:
                    try:
                        name = self._handle.name()
                    except RuntimeError:
                        name = "Unknown"
                    progress_callback(
                        {
                            "status": "downloading",
                            "name": name,
                            "progress": progress,
                            "speed": speed_mbps,
                            "peers": peers,
                            "downloaded": downloaded / 1024 / 1024,
                            "total": total_size / 1024 / 1024,
                            "eta": eta,
                        }
                    )

                time.sleep(0.5)
                if time.time() - start_time > timeout:
                    raise TimeoutError("Download timeout")

            if progress_callback:
                try:
                    name = self._handle.name()
                except RuntimeError:
                    name = "Unknown"
                progress_callback({"status": "complete", "name": name})

            try:
                result_path = os.path.join(save_path, self._handle.name())
                self._session.remove_torrent(self._handle)
                with self._lock:
                    self._torrent_removed = True
            except RuntimeError:
                raise DownloadCancelledError("Download cancelled by user")
            return result_path

        except DownloadCancelledError:
            raise
        except Exception as e:
            if "invalid torrent handle" in str(e).lower():
                raise DownloadCancelledError("Download cancelled by user")
            raise
        finally:
            self._cleanup()


class DownloadCancelledError(Exception):
    """Raised when download is cancelled by user."""

    pass


def download_by_magnet(
    magnet_link: str, save_path: str, timeout: int = 300, progress_callback=None
) -> str:
    """Download a torrent by magnet link with progress tracking."""
    manager = DownloadManager()
    return manager.download(magnet_link, save_path, timeout, progress_callback)
