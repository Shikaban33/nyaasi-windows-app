"""The local HTTP server players read from (streaming.server.StreamServer).

Uses a fake stream (no libtorrent) and a LocalSource on a temp file. Guards:
Range parsing (suffix, clipped end, multi-range, inverted/bad unit -> 200,
past EOF -> 416 with "bytes */size"), HEAD, keep-alive across requests, 404;
and the cancellation bugs: reads stalled on missing pieces must stop when the
player disconnects (VLC drops the connection on every seek), a stale
connection must not keep reading, unregister() must end a transfer blocked on
a paused player, and shutdown() must return quickly with connections open.
"""

import http.client
import os
import socket
import threading
import time
import unittest
import urllib.parse

import helpers
from helpers.seeder import wait_until

from nyaatorrent.streaming.engine import StreamClosedError
from nyaatorrent.streaming.local import LocalSource
from nyaatorrent.streaming.server import StreamServer, _parse_range

SIZE = 3 * 1024 * 1024 + 123
DATA = os.urandom(SIZE)
PIECE = 256 * 1024


class _File:
    name = "ep 1 [x].mkv"  # quoted in the URL
    size = SIZE


class FakeStream:
    """Pieces >= stall_from never arrive until `release` is set."""

    def __init__(self, cancel_aware=True):
        self.file = _File()
        self._closed = False
        self.stall_from = None
        self.release = threading.Event()
        self.reads = []
        self.waiting = 0
        if cancel_aware:
            self.read = self._read_cancel

    @property
    def closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def _wait(self, offset, cancelled=None):
        if self.stall_from is not None and offset >= self.stall_from:
            self.waiting += 1
            try:
                while not self.release.wait(0.05):
                    if self._closed:
                        raise StreamClosedError("closed")
                    if cancelled is not None and cancelled():
                        raise StreamClosedError("cancelled")
            finally:
                self.waiting -= 1

    def read(self, offset, length):
        self._wait(offset)
        return self._data(offset, length)

    def _read_cancel(self, offset, length, cancelled=None):
        self._wait(offset, cancelled)
        return self._data(offset, length)

    def _data(self, offset, length):
        self.reads.append(offset)
        length = min(length, PIECE - offset % PIECE, SIZE - offset)
        return DATA[offset : offset + max(0, length)]


def raw_get(port, path, extra=""):
    sock = socket.create_connection(("127.0.0.1", port))
    sock.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n{extra}\r\n".encode())
    return sock


class ParseRange(unittest.TestCase):
    def test_cases(self):
        self.assertEqual(_parse_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(_parse_range("bytes=90-", 100), (90, 99))
        self.assertEqual(_parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(_parse_range("bytes=95-200", 100), (95, 99))
        self.assertIs(_parse_range("bytes=100-", 100), False)
        self.assertIs(_parse_range("bytes=-0", 100), False)
        self.assertIsNone(_parse_range("bytes=50-10", 100))
        self.assertIsNone(_parse_range("items=1-2", 100))
        self.assertEqual(_parse_range("bytes=0-9, 20-29", 100), (0, 9))


class HttpProtocol(unittest.TestCase):
    def setUp(self):
        self.srv = StreamServer()
        self.addCleanup(self.srv.shutdown)
        self.stream = FakeStream()
        url = self.srv.register(self.stream)
        self.path = urllib.parse.urlparse(url).path
        self.conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        self.addCleanup(self.conn.close)

    def req(self, method="GET", rng=None, path=None):
        headers = {"Range": rng} if rng else {}
        self.conn.request(method, path or self.path, headers=headers)
        r = self.conn.getresponse()
        return r, r.read()

    def test_url_quotes_file_name(self):
        self.assertNotIn(" ", self.path)
        self.assertTrue(self.path.endswith("/ep%201%20%5Bx%5D.mkv"), self.path)

    def test_requests_on_one_keep_alive_connection(self):
        r, b = self.req()
        self.assertEqual((r.status, b == DATA), (200, True))
        r, b = self.req(rng="bytes=100-199")
        self.assertEqual(r.status, 206)
        self.assertEqual(b, DATA[100:200])
        self.assertEqual(r.getheader("Content-Range"), f"bytes 100-199/{SIZE}")
        r, b = self.req(rng="bytes=-500")
        self.assertEqual((r.status, b), (206, DATA[-500:]))
        r, b = self.req(rng=f"bytes={SIZE - 10}-{SIZE + 1000}")
        self.assertEqual((r.status, b), (206, DATA[-10:]))
        self.assertEqual(r.getheader("Content-Length"), "10")
        r, b = self.req(rng=f"bytes={SIZE}-")
        self.assertEqual((r.status, b), (416, b""))
        self.assertEqual(r.getheader("Content-Range"), f"bytes */{SIZE}")
        r, b = self.req(rng="bytes=-0")
        self.assertEqual(r.status, 416)
        r, b = self.req(rng="bytes=0-9,20-29")
        self.assertEqual((r.status, b), (206, DATA[:10]))
        r, b = self.req(rng="bytes=50-10")
        self.assertEqual((r.status, len(b)), (200, SIZE))
        r, b = self.req(rng="items=1-2")
        self.assertEqual((r.status, len(b)), (200, SIZE))
        r, b = self.req("HEAD")
        self.assertEqual((r.status, b), (200, b""))
        self.assertEqual(r.getheader("Content-Length"), str(SIZE))
        r, b = self.req("HEAD", rng="bytes=10-")
        self.assertEqual(r.status, 206)
        self.assertEqual(r.getheader("Content-Length"), str(SIZE - 10))
        r, b = self.req(rng="bytes=0-0")
        self.assertEqual((r.status, b), (206, DATA[:1]))  # still the same socket
        r, b = self.req(path="/nope/x.mkv")
        self.assertEqual(r.status, 404)


class Cancellation(unittest.TestCase):
    def setUp(self):
        self.srv = StreamServer()
        self.addCleanup(self.srv.shutdown)

    def register(self, stream):
        return urllib.parse.urlparse(self.srv.register(stream)).path

    def test_stalled_reads_stop_when_player_disconnects(self):
        stream = FakeStream(cancel_aware=True)
        stream.stall_from = 2 * PIECE
        path = self.register(stream)
        socks = [
            raw_get(self.srv.port, path, f"Range: bytes={2 * PIECE + i}-\r\n")
            for i in range(5)
        ]
        self.assertTrue(wait_until(lambda: stream.waiting == 5, 3))
        for s in socks:
            s.close()
        self.assertTrue(
            wait_until(lambda: stream.waiting == 0, 3),
            f"{stream.waiting} reads still waiting after the player left",
        )

    def test_stale_connection_stops_after_pending_read(self):
        stream = FakeStream(cancel_aware=False)
        stream.stall_from = PIECE
        path = self.register(stream)
        sock = raw_get(self.srv.port, path)
        self.assertTrue(wait_until(lambda: stream.waiting == 1, 3))
        sock.close()
        before = len(stream.reads)
        stream.release.set()
        time.sleep(0.5)
        self.assertLessEqual(len(stream.reads) - before, 1)

    def test_unregister_ends_blocked_transfer(self):
        stream = FakeStream(cancel_aware=False)
        path = self.register(stream)
        sock = socket.create_connection(("127.0.0.1", self.srv.port))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        self.addCleanup(sock.close)
        time.sleep(0.5)  # the paused player: nothing is read from the socket
        handlers = self._handler_threads()
        self.assertGreaterEqual(handlers, 1)
        self.srv.unregister(stream)
        self.assertTrue(
            wait_until(lambda: self._handler_threads() < handlers, 3),
            "transfer to a paused player kept its thread after unregister()",
        )

    def test_shutdown_returns_quickly(self):
        stream = FakeStream(cancel_aware=False)
        stream.stall_from = 0
        path = self.register(stream)
        idle = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        idle.request("HEAD", path)
        idle.getresponse().read()
        stalled = raw_get(self.srv.port, path)
        self.addCleanup(stalled.close)
        self.addCleanup(idle.close)
        time.sleep(0.3)
        done = threading.Event()
        threading.Thread(
            target=lambda: (self.srv.shutdown(), done.set()), daemon=True
        ).start()
        self.assertTrue(done.wait(5), "shutdown() hung with connections open")
        stream.close()
        self.srv.shutdown()  # twice is fine

    @staticmethod
    def _handler_threads():
        return sum(1 for t in threading.enumerate() if "process_request" in t.name)


class LocalFileOverHttp(unittest.TestCase):
    """LocalSource (finished downloads) through the same server."""

    def test_ranges_and_unregister(self):
        folder = helpers.fresh_dir("http_local")
        path = folder / "Show - 01.mkv"
        data = os.urandom(1024 * 1024 + 7)
        path.write_bytes(data)
        src = LocalSource(path)
        src.select(src.video_files()[0])
        srv = StreamServer()
        self.addCleanup(srv.shutdown)
        u = urllib.parse.urlparse(srv.register(src))

        def get(rng=None):
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
            c.request("GET", u.path, headers={"Range": rng} if rng else {})
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, body

        self.assertEqual(get(), (200, data))
        self.assertEqual(get("bytes=100-199"), (206, data[100:200]))
        self.assertEqual(get(f"bytes={len(data) - 10}-"), (206, data[-10:]))
        self.assertEqual(get(f"bytes={len(data)}-")[0], 416)
        srv.unregister(src)
        self.assertEqual(get()[0], 404)


if __name__ == "__main__":
    unittest.main()
