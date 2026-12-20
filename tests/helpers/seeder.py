"""A local libtorrent seeder and offline "app" sessions.

Everything listens on 127.0.0.1 with DHT, LSD, UPnP and NAT-PMP off, and the
magnets carry the seeder's address (x.pe=127.0.0.1:port), so nothing reaches
the internet. Call make_offline() before streaming: the app normally appends
public trackers to every torrent.

Batches use unaligned file sizes by default, so neighbouring episodes share a
boundary piece (the case behind the .parts / file_too_short bug).
"""

from __future__ import annotations

import random
import shutil
import time
from pathlib import Path

import libtorrent as lt

from helpers import MB, TEST_ROOT

OFFLINE_SETTINGS = {
    "listen_interfaces": "127.0.0.1:0",
    "enable_dht": False,
    "enable_lsd": False,
    "enable_upnp": False,
    "enable_natpmp": False,
    "allow_multiple_connections_per_ip": True,
}


def make_offline() -> None:
    """No public trackers on streams and downloads (they're module constants)."""
    from nyaatorrent.backend import torrent_service
    from nyaatorrent.streaming import engine

    engine.EXTRA_TRACKERS = []
    torrent_service.EXTRA_TRACKERS = ()


def leech_session(**extra: object) -> lt.session:
    """An app-like session (as torrent_service makes it), offline."""
    C = lt.alert.category_t
    return lt.session(
        {
            **OFFLINE_SETTINGS,
            "min_reconnect_time": 1,
            "close_redundant_connections": False,
            "alert_mask": C.error_notification
            | C.storage_notification
            | C.status_notification,
            **extra,
        }
    )


def offline_service(active_downloads: int = 2, resume_dir: Path | None = None):
    """The app's TorrentService with its session taken offline."""
    from nyaatorrent.backend.torrent_service import TorrentService

    make_offline()
    svc = TorrentService(active_downloads, resume_dir=resume_dir)
    svc.session.apply_settings({**OFFLINE_SETTINGS, "min_reconnect_time": 1})
    return svc


class LocalSeeder:
    """Seeds `files` (name, size) as one torrent folder `name`.

    rate: upload limit in bytes/s (set_upload_limit on the torrent, which also
    applies to local peers). piece: piece size; with the default unaligned
    sizes, each pair of neighbouring files shares a piece.
    """

    def __init__(
        self,
        name: str = "Show",
        files: tuple[tuple[str, int], ...] = (("ep1.mkv", 24 * MB),),
        rate: int = 3 * MB,
        piece: int = 256 * 1024,
        seed: int = 1,
        source: Path | None = None,
    ) -> None:
        """`source`: seed the files of this existing folder instead (copied
        or hard-linked in), e.g. real videos for playback tests."""
        self.name = name
        self.root = TEST_ROOT / "seeds" / f"{name}-{seed}-{piece}"
        folder = self.root / name
        if source is not None:
            shutil.rmtree(self.root, ignore_errors=True)
            folder.mkdir(parents=True)
            for src in sorted(Path(source).iterdir()):
                if src.is_file():
                    link_or_copy(src, folder / src.name)
        else:
            folder.mkdir(parents=True, exist_ok=True)
            rnd = random.Random(seed)
            for fname, size in files:
                path = folder / fname
                if not path.exists() or path.stat().st_size != size:
                    path.write_bytes(rnd.randbytes(size))
        fs = lt.file_storage()
        lt.add_files(fs, str(folder))
        ct = lt.create_torrent(fs, piece, flags=lt.create_torrent.v1_only)
        lt.set_piece_hashes(ct, str(self.root))
        self.torrent_bytes = lt.bencode(ct.generate())
        self.info = lt.torrent_info(lt.bdecode(self.torrent_bytes))
        self.session = lt.session(OFFLINE_SETTINGS)
        p = lt.add_torrent_params()
        p.ti = self.info
        p.save_path = str(self.root)
        p.flags |= lt.torrent_flags.seed_mode
        p.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
        self.handle = self.session.add_torrent(p)
        self.set_rate(rate)
        deadline = time.monotonic() + 10
        while not self.session.listen_port() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.port = self.session.listen_port()
        self.info_hash = str(self.info.info_hashes().v1)
        self.magnet = lt.make_magnet_uri(self.info) + f"&x.pe=127.0.0.1:{self.port}"

    def set_rate(self, rate: int) -> None:
        self.handle.set_upload_limit(rate)

    def path(self, fname: str) -> Path:
        return self.root / self.name / fname

    def data(self, fname: str) -> bytes:
        return self.path(fname).read_bytes()

    def close(self) -> None:
        if self.session is not None:
            self.session.remove_torrent(self.handle)
            self.session.pause()
            self.session = None

    def __enter__(self) -> LocalSeeder:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def link_or_copy(src: Path, dst: Path) -> None:
    try:
        dst.hardlink_to(src)
    except OSError:
        shutil.copyfile(src, dst)


def wait_until(cond, timeout: float, interval: float = 0.05) -> bool:
    """Poll `cond` until true or `timeout` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(interval)
    return bool(cond())


class LocalTracker:
    """An HTTP tracker on 127.0.0.1 that answers every announce with `peers`
    ((host, port) pairs, e.g. a LocalSeeder's). For clients that don't use the
    magnet's x.pe peers, and to test the Go engine's tracker path: add `tr=<url>`
    to the magnet (see magnet_for)."""

    def __init__(self, peers: list[tuple[str, int]]) -> None:
        import socket
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        compact = b"".join(socket.inet_aton(h) + p.to_bytes(2, "big") for h, p in peers)
        self.announces = 0
        tracker = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                tracker.announces += 1
                body = lt.bencode({"interval": 5, "min interval": 1, "peers": compact})
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/announce"

    def magnet_for(self, seeder: LocalSeeder) -> str:
        """The seeder's magnet with this tracker added."""
        from urllib.parse import quote

        return f"{seeder.magnet}&tr={quote(self.url, safe='')}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> LocalTracker:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
