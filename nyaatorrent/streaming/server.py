"""A tiny local HTTP server that serves StreamSessions to video players.

Players (Qt's built-in player, VLC, mpv) all understand HTTP with Range
requests, which is how they seek. The server listens on 127.0.0.1 only and
each stream gets a random URL token.
"""

from __future__ import annotations

import mimetypes
import re
import secrets
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

from nyaatorrent.streaming.engine import StreamClosedError, StreamSession

CHUNK_SIZE = 256 * 1024
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

mimetypes.add_type("video/x-matroska", ".mkv")


class _QuietHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request: object, client_address: object) -> None:
        # A player closing its connection (VLC does on every stop or seek) is
        # normal: don't print it as a traceback. Anything else still is.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class StreamServer:
    def __init__(self) -> None:
        self._streams: dict[str, StreamSession] = {}
        self._httpd = _QuietHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True  # don't wait for players on exit
        self._httpd.streams = self._streams
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="stream-server", daemon=True
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def register(self, stream: StreamSession) -> str:
        """Make `stream` available and return its URL. Requires a selected file."""
        token = secrets.token_urlsafe(12)
        self._streams[token] = stream
        return f"http://127.0.0.1:{self.port}/{token}/{quote(stream.file.name)}"

    def unregister(self, stream: StreamSession) -> None:
        for token, registered in list(self._streams.items()):
            if registered is stream:
                del self._streams[token]

    def shutdown(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def _serve(self, send_body: bool) -> None:
        token = self.path.lstrip("/").split("/", 1)[0]
        stream = self.server.streams.get(token)
        if stream is None or stream.file is None or stream.closed:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        size = stream.file.size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        match = _RANGE_RE.fullmatch(self.headers.get("Range", "").strip())
        if match and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                if match.group(2):
                    end = min(int(match.group(2)), size - 1)
            else:  # "bytes=-N" means the last N bytes
                start = max(0, size - int(match.group(2)))
            if start >= size or start > end:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT

        content_type = mimetypes.guess_type(stream.file.name)[0]
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not send_body:
            return

        position = start
        try:
            while position <= end:
                data = stream.read(position, min(CHUNK_SIZE, end - position + 1))
                if not data:
                    break
                self.wfile.write(data)
                position += len(data)
        except (StreamClosedError, OSError, RuntimeError):
            # Stream closed, or the player dropped the connection (e.g. to seek)
            self.close_connection = True

    def log_message(self, format: str, *args: object) -> None:
        pass  # keep the console quiet
