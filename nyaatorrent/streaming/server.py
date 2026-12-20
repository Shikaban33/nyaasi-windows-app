"""A tiny local HTTP server that serves StreamSessions to video players.

Players (Qt's built-in player, VLC, mpv) all understand HTTP with Range
requests, which is how they seek. The server listens on 127.0.0.1 only and
each stream gets a random URL token.

VLC opens a new connection for every seek and closes the old one. A transfer
whose player has gone, whose URL was unregistered (episode switch) or whose
server is shutting down stops at once instead of reading on into stale data.
"""

from __future__ import annotations

import inspect
import mimetypes
import re
import secrets
import select
import socket
import sys
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

from nyaatorrent.streaming.engine import StreamClosedError, StreamSession

# Bytes per read. StreamSession.read() returns at most up to the end of the
# piece, so data goes out as soon as each piece arrives; this only caps a read
# of pieces that are already on disk.
CHUNK_SIZE = 256 * 1024
IDLE_TIMEOUT = 120.0  # seconds a keep-alive connection may wait for a request
# While a player isn't taking data (paused), check this often whether the
# transfer is still wanted
SEND_CHECK_EVERY = 0.5
_RANGE_RE = re.compile(r"bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*(,.*)?", re.IGNORECASE)

mimetypes.add_type("video/x-matroska", ".mkv")


class _Cancelled(Exception):
    """The transfer is no longer wanted (player gone, URL dropped, shutdown)."""


def _parse_range(header: str, size: int) -> tuple[int, int] | None | bool:
    """The first byte range of a Range header as (start, end), inclusive.

    None: no usable Range header, serve the whole file (RFC 9110 says to
    ignore a malformed one). False: the range can't be satisfied (416).
    Only the first range of a multi-range request is served.
    """
    match = _RANGE_RE.fullmatch(header.strip())
    if not match or not (match.group(1) or match.group(2)):
        return None
    if match.group(1):
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else size - 1
        if start >= size:
            return False
        if end < start:
            return None  # invalid range: ignored, like a malformed header
        end = min(end, size - 1)
    else:  # "bytes=-N" means the last N bytes
        suffix = int(match.group(2))
        if suffix == 0:
            return False
        start, end = max(0, size - suffix), size - 1
    if start >= size:
        return False
    return start, end


def _accepts_cancel(read: object) -> bool:
    """Whether stream.read() takes a `cancelled` callable to stop waiting."""
    try:
        return "cancelled" in inspect.signature(read).parameters
    except (TypeError, ValueError):
        return False


class _QuietHTTPServer(ThreadingHTTPServer):
    daemon_threads = True  # don't wait for players on exit
    block_on_close = False

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.streams: dict[str, StreamSession] = {}
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        # Open connections, and the token each last served (None: none yet)
        self.connections: dict[socket.socket, str | None] = {}

    def handle_error(self, request: object, client_address: object) -> None:
        # A player closing its connection (VLC does on every stop or seek), or
        # the server cutting connections on shutdown, is normal: don't print
        # it as a traceback. Anything else still is.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        if isinstance(exc, (OSError, ValueError)) and self.stopping.is_set():
            return
        super().handle_error(request, client_address)

    def drop_connections(self, token: str | None = None) -> None:
        """Cut the connections serving `token` (all connections by default),
        so threads blocked sending to a paused player return."""
        with self.lock:
            sockets = [
                sock
                for sock, serving in self.connections.items()
                if token is None or serving == token
            ]
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed


class StreamServer:
    def __init__(self) -> None:
        self._httpd = _QuietHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="stream-server",
            daemon=True,
        )
        self._thread.start()
        self._shut_down = False

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def register(self, stream: StreamSession) -> str:
        """Make `stream` available and return its URL. Requires a selected file."""
        token = secrets.token_urlsafe(12)
        with self._httpd.lock:
            self._httpd.streams[token] = stream
        return f"http://127.0.0.1:{self.port}/{token}/{quote(stream.file.name)}"

    def unregister(self, stream: StreamSession) -> None:
        """Stop serving `stream`'s URLs, and end transfers still running on them."""
        with self._httpd.lock:
            tokens = [t for t, s in self._httpd.streams.items() if s is stream]
            for token in tokens:
                del self._httpd.streams[token]
        for token in tokens:
            self._httpd.drop_connections(token)

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        self._httpd.stopping.set()
        with self._httpd.lock:
            self._httpd.streams.clear()
        self._httpd.drop_connections()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # headers and small chunks go out at once
    server: _QuietHTTPServer

    def setup(self) -> None:
        super().setup()
        with self.server.lock:
            self.server.connections[self.connection] = None

    def finish(self) -> None:
        with self.server.lock:
            self.server.connections.pop(self.connection, None)
        try:
            super().finish()
        except OSError:
            pass  # the socket was already cut

    def handle_one_request(self) -> None:
        if self.server.stopping.is_set():
            self.close_connection = True
            return
        # An idle keep-alive connection gives up after a while
        self.connection.settimeout(IDLE_TIMEOUT)
        super().handle_one_request()

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def _serve(self, send_body: bool) -> None:
        self.connection.settimeout(SEND_CHECK_EVERY)
        token = self.path.lstrip("/").split("/", 1)[0]
        with self.server.lock:
            stream = self.server.streams.get(token)
        video = stream.file if stream is not None else None
        if stream is None or video is None or stream.closed:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        size = video.size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        byte_range = _parse_range(self.headers.get("Range", ""), size)
        if byte_range is False:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if byte_range is not None:
            start, end = byte_range
            status = HTTPStatus.PARTIAL_CONTENT

        content_type = mimetypes.guess_type(video.name)[0]
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not send_body or end < start:
            return

        with self.server.lock:
            if self.server.streams.get(token) is not stream:
                self.close_connection = True  # unregistered meanwhile
                return
            self.server.connections[self.connection] = token
        try:
            self._send_body(token, stream, video, start, end)
        except (_Cancelled, StreamClosedError, OSError, RuntimeError, ValueError):
            # The body is cut short of its Content-Length: the connection
            # can't be reused (the player reconnects, e.g. after a seek).
            self.close_connection = True

    def _send_body(
        self, token: str, stream: StreamSession, video: object, start: int, end: int
    ) -> None:
        def cancelled() -> bool:
            return (
                self.server.stopping.is_set()
                or stream.closed
                or stream.file is not video  # switched to another episode
                or self.server.streams.get(token) is not stream
                or self._client_gone()
            )

        kwargs = {"cancelled": cancelled} if _accepts_cancel(stream.read) else {}
        position = start
        while position <= end:
            if cancelled():
                raise _Cancelled
            data = stream.read(position, min(CHUNK_SIZE, end - position + 1), **kwargs)
            if not data:
                raise _Cancelled  # the file ended early: can't fill the body
            if cancelled():
                raise _Cancelled  # e.g. the player seeked while we waited
            self._send(data, cancelled)
            position += len(data)

    def _send(self, data: bytes, cancelled: Callable[[], bool]) -> None:
        """Send all of `data`. A paused player stops taking it: wait as long
        as it likes, but give up once the transfer is no longer wanted.
        (Closing the socket from another thread doesn't wake a blocked send
        on Windows.)"""
        view = memoryview(data)
        while view:
            try:
                view = view[self.connection.send(view) :]
            except TimeoutError:
                if cancelled():
                    raise _Cancelled from None

    def _client_gone(self) -> bool:
        """Whether the player closed its end of the connection."""
        sock = self.connection
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            # Readable with no data means closed. (Data would be the player's
            # next request, sent early: it is still there.)
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def log_message(self, format: str, *args: object) -> None:
        pass  # keep the console quiet
