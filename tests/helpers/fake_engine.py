"""A fake torrentengine-server (the Go engine's sidecar), for fast tests.

Run as a script: `python fake_engine.py -data D [-meta M] [-state S] ...`.
It speaks the wire protocol of torrent-engine's PROTOCOL.md (handshake on
stdout, exits on stdin EOF or POST /shutdown, token paths, handles counted
per torrent), but downloads nothing: a torrent's files are read from
$FAKE_ENGINE_SOURCE/<file path> (the folder a .torrent was made from), and
preloads finish at once ($FAKE_ENGINE_PRELOAD_DELAY seconds later if set).

Torrents need their file list from a .torrent (given at open or saved in
-meta); a bare magnet never gets metadata. As in the real engine, a later
open of the same torrent with a .torrent adds the file list to it, and its
trackers are merged in. Stream URLs may carry ?client= (ignored here: the
fake never ends an older request). GET /<token>/log returns every
request made so far ([method, path, body]), for assertions.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import libtorrent as lt

ARGS: dict[str, str] = {}
SOURCE = Path(os.environ.get("FAKE_ENGINE_SOURCE", "."))
PRELOAD_DELAY = float(os.environ.get("FAKE_ENGINE_PRELOAD_DELAY", "0"))
TOKEN = secrets.token_hex(16)
LOCK = threading.Lock()
LOG: list = []
TORRENTS: dict[str, dict] = {}  # info hash -> {"info", "refs", "trackers"}
HANDLES: dict[int, str] = {}  # handle -> info hash
PRELOADS: dict[int, dict] = {}
COUNTER = {"handle": 0, "preload": 0}
SHUTDOWN = threading.Event()


def _files(info: lt.torrent_info) -> list[dict]:
    fs = info.files()
    return [
        {"index": i, "path": fs.file_path(i), "size": fs.file_size(i)}
        for i in range(fs.num_files())
    ]


def _magnet_hash(magnet: str) -> str:
    match = re.search(r"urn:btih:([0-9a-fA-F]{40})", magnet)
    return match.group(1).lower() if match else ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else {}

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_POST(self):
        self._route("POST")

    def _route(self, method: str) -> None:
        url = urlparse(self.path)
        parts = [unquote(p) for p in url.path.strip("/").split("/")]
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = self._body() if method == "POST" else {}
        if not parts or parts[0] != TOKEN:
            return self._json(404, {"error": "not found"})
        parts = parts[1:]
        with LOCK:
            LOG.append(
                [
                    method,
                    "/" + "/".join(parts) + (f"?{url.query}" if url.query else ""),
                    body,
                ]
            )
        try:
            self._handle(method, parts, query, body)
        except KeyError:
            self._json(404, {"error": "unknown handle"})

    def _torrent(self, handle: str) -> tuple[str, dict]:
        key = HANDLES[int(handle)]
        return key, TORRENTS[key]

    def _handle(self, method, parts, query, body) -> None:  # noqa: C901
        if parts == ["log"]:
            with LOCK:
                return self._json(200, {"log": list(LOG)})
        if parts == ["open"] and method == "POST":
            info = None
            if body.get("torrent"):
                try:
                    info = lt.torrent_info(
                        lt.bdecode(base64.b64decode(body["torrent"]))
                    )
                except (RuntimeError, TypeError, ValueError):
                    return self._json(400, {"error": "bad .torrent"})
            key = _magnet_hash(body.get("magnet", ""))
            if info is not None:
                if key and key != str(info.info_hashes().v1):
                    return self._json(400, {"error": "not the magnet's torrent"})
                key = str(info.info_hashes().v1)
            if not key:
                return self._json(400, {"error": "nothing to open"})
            meta = Path(ARGS.get("-meta", "")) / f"{key}.torrent"
            if info is None and ARGS.get("-meta") and meta.is_file():
                info = lt.torrent_info(str(meta))
            with LOCK:
                t = TORRENTS.setdefault(key, {"info": None, "refs": 0})
                t["info"] = t["info"] or info
                t["refs"] += 1
                trackers = t.setdefault("trackers", [])
                trackers += [x for x in body.get("trackers") or [] if x not in trackers]
                COUNTER["handle"] += 1
                handle = COUNTER["handle"]
                HANDLES[handle] = key
            (Path(ARGS["-data"]) / f"{key}.go").mkdir(parents=True, exist_ok=True)
            return self._json(
                200, {"handle": handle, "info_hash": key, "cache_entry": f"{key}.go"}
            )
        if parts[0] == "t" and len(parts) == 2:
            key, t = self._torrent(parts[1])
            info = t["info"]
            return self._json(200, {
                "info_hash": key,
                "name": info.name() if info else "",
                "has_metadata": info is not None,
                "cache_entry": f"{key}.go",
                "piece_length": info.piece_length() if info else 0,
                "files": _files(info) if info else [],
            })  # fmt: skip
        if parts[0] == "t" and parts[2:] == ["stats"]:
            key, t = self._torrent(parts[1])
            info = t["info"]
            stats = {
                "has_metadata": info is not None, "metadata_from": "torrent",
                "peers": 1, "seeds": 1, "download_bps": 1024 * 1024,
                "bytes_completed": 0, "total_bytes": info.total_size() if info else 0,
                "metadata_ms": 1, "first_peer_ms": 1, "first_data_ms": 1,
                "waiting_for_network": False, "problem": "",
            }  # fmt: skip
            if "file" in query and info is not None:
                stats["file_bytes_completed"] = 0
            return self._json(200, stats)
        if parts[0] == "t" and parts[2:] == ["preload"]:
            key, t = self._torrent(parts[1])
            files = _files(t["info"])
            f = files[int(body["file"])]
            total = min(f["size"], body.get("head", 0)) + min(
                f["size"], body.get("tail", 0)
            )
            if body.get("resume_at") and body.get("resume_bytes"):
                total += body["resume_bytes"]
            with LOCK:
                COUNTER["preload"] += 1
                pid = COUNTER["preload"]
                PRELOADS[pid] = {
                    "total": total,
                    "start": time.monotonic(),
                    "body": body,
                    "handle": int(parts[1]),
                }
            return self._json(200, {"preload": pid})
        if parts[0] == "t" and parts[2:] in (["readahead"], ["reannounce"]):
            self._torrent(parts[1])
            return self._json(200, {})
        if parts[0] == "t" and parts[2:] == ["close"]:
            handle = int(parts[1])
            with LOCK:
                key = HANDLES.pop(handle)
                t = TORRENTS[key]
                t["refs"] -= 1
                for pid in [p for p, v in PRELOADS.items() if v["handle"] == handle]:
                    del PRELOADS[pid]
                last = t["refs"] == 0
                if last:
                    del TORRENTS[key]
            if last and body.get("delete"):
                shutil.rmtree(Path(ARGS["-data"]) / f"{key}.go", ignore_errors=True)
            return self._json(200, {})
        if parts[0] == "p" and len(parts) == 2:
            p = PRELOADS[int(parts[1])]
            ready = time.monotonic() - p["start"] >= PRELOAD_DELAY
            done = p["total"] if ready else 0
            return self._json(
                200,
                {"total": p["total"], "done": done, "head": done, "finished": ready},
            )
        if parts[0] == "p" and parts[2:] == ["cancel"]:
            with LOCK:
                PRELOADS.pop(int(parts[1]), None)
            return self._json(200, {})
        if parts == ["status"]:
            return self._json(
                200,
                {
                    "running": True,
                    "problem": "",
                    "network_allowed": True,
                    "open_handles": len(HANDLES),
                },
            )
        if parts == ["shutdown"]:
            self._json(200, {})
            SHUTDOWN.set()
            return
        if parts[0] == "stream" and len(parts) >= 3:
            return self._stream(method, int(parts[1]), int(parts[2]))
        self._json(404, {"error": "no such path"})

    def _stream(self, method: str, handle: int, index: int) -> None:
        key = HANDLES[handle]
        info = TORRENTS[key]["info"]
        if info is None:
            return self._json(404, {"error": "no metadata"})
        f = _files(info)[index]
        size = f["size"]
        start, end = 0, size - 1
        status = 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match:
            if match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2) or size - 1), size - 1)
            else:
                start = max(0, size - int(match.group(2)))
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header(
            "Content-Type",
            mimetypes.guess_type(f["path"])[0] or "application/octet-stream",
        )
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if method == "HEAD":
            return
        with open(SOURCE / f["path"], "rb") as fh:
            fh.seek(start)
            self.wfile.write(fh.read(end - start + 1))


def main() -> None:
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if (
            arg.startswith("-")
            and i + 1 < len(args)
            and not args[i + 1].startswith("-")
        ):
            ARGS[arg] = args[i + 1]
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hello = {"port": server.server_address[1], "token": TOKEN, "version": "fake"}
    sys.stdout.write(json.dumps(hello) + "\n")
    sys.stdout.flush()

    def watch_stdin():
        sys.stdin.buffer.read()  # EOF: the app is gone
        SHUTDOWN.set()

    threading.Thread(target=watch_stdin, daemon=True).start()
    SHUTDOWN.wait()
    server.shutdown()


if __name__ == "__main__":
    main()
