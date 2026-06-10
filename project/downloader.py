import os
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
    ses.listen_on(6881, 6891)
    ses.add_dht_router("router.utorrent.com", 6881)
    ses.add_dht_router("dht.transmissionbt.com", 6881)
    ses.add_dht_router("router.bitcomet.com", 6881)
    return ses


def download_by_magnet(
    magnet_link: str, save_path: str, timeout: int = 300, progress_callback=None
) -> str:
    """Download a torrent by magnet link with progress tracking."""
    os.makedirs(save_path, exist_ok=True)
    ses = _create_optimized_session()

    params = {
        "save_path": save_path,
        "storage_mode": lt.storage_mode_t.storage_mode_sparse,
    }

    handle = lt.add_magnet_uri(ses, magnet_link, params)

    extra_trackers = [
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.stealth.si:80/announce",
    ]
    for tracker in extra_trackers:
        handle.add_tracker({"url": tracker})

    start_time = time.time()
    while not handle.has_metadata():
        if time.time() - start_time > timeout:
            raise TimeoutError("Metadata timeout")
        if progress_callback:
            progress_callback({"status": "fetching_metadata", "name": handle.name()})
        time.sleep(0.5)

    total_size = handle.torrent_file().total_size()

    while handle.status().state != lt.torrent_status.seeding:
        s = handle.status()
        progress = s.progress * 100
        speed_mbps = s.download_rate / 1024 / 1024
        downloaded = s.total_done
        peers = s.num_peers

        if s.download_rate > 0:
            eta_seconds = (total_size - downloaded) / s.download_rate
            eta = f"{int(eta_seconds // 60)}m {int(eta_seconds % 60)}s"
        else:
            eta = "∞"

        if progress_callback:
            progress_callback(
                {
                    "status": "downloading",
                    "name": handle.name(),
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
        progress_callback({"status": "complete", "name": handle.name()})

    result_path = os.path.join(save_path, handle.name())
    ses.remove_torrent(handle)
    return result_path
