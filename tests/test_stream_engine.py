"""StreamSession against a throttled local seeder (slow: NYAATORRENT_SLOW=1).

Covers the stuck-stream recovery in check_health() (scenarios: normal, handle
paused behind our back, file priorities zeroed, downloaded data cut short or
deleted on disk, read-only file), reads ending on switch/close, and VLC-like
rapid seeks through the HTTP server.

Guards: the .parts / file_too_short 0-peers bug (picking the next episode
while the piece it shares with the playing one is half-downloaded made
libtorrent export it to the .parts file, fail with file_too_short and pause
the torrent: "0 peers" forever); reads blocked forever after a switch or
close; stale reads from old connections after seeks; the session's info hash
(release-picker's info_hash_of since 0.2.0) is the torrent's own for an
upper-case hex magnet, and a link that is no magnet still raises RuntimeError.
"""

import os
import socket
import stat
import threading
import time
import unittest
import urllib.parse

import helpers
import libtorrent as lt
from helpers import MB
from helpers.seeder import LocalSeeder, leech_session, make_offline, wait_until

from nyaatorrent.streaming.engine import StreamClosedError, StreamSession
from nyaatorrent.streaming.server import StreamServer


class MagnetForms(unittest.TestCase):
    """The info hash comes from release-picker's info_hash_of (it was
    libtorrent's): upper-case hex gives the torrent's own lower-case hash, and
    a link that is no magnet still fails with RuntimeError, as it did."""

    @helpers.slow
    def test_upper_case_hex_magnet(self):
        make_offline()
        key = "0123456789abcdef0123456789abcdef01234567"
        ses = leech_session()
        out = helpers.fresh_dir("magnet_upper")
        s = StreamSession(ses, f"magnet:?xt=urn:btih:{key.upper()}&dn=x", str(out))
        self.addCleanup(s.close)
        self.assertEqual(s.info_hash, key)
        self.assertEqual(str(s.handle.info_hashes().v1), key)
        self.assertFalse(s.has_metadata())

    def test_not_a_magnet_raises_runtime_error(self):
        out = helpers.fresh_dir("magnet_bad")
        for link in ("", "not a magnet", "magnet:?xt=urn:btih:zz"):
            with self.subTest(link=link):
                with self.assertRaises(RuntimeError):
                    StreamSession(None, link, str(out))


class SeededStream(unittest.TestCase):
    """setUp: a seeder, an app session and a StreamSession on episode 0."""

    files = (("ep1.mkv", 16 * MB),)
    rate = 2 * MB
    piece = 256 * 1024
    prebuffer = 2 * MB

    def setUp(self):
        make_offline()
        self.seeder = LocalSeeder(
            name=type(self).__name__, files=self.files, rate=self.rate, piece=self.piece
        )
        self.addCleanup(self.seeder.close)
        self.ses = leech_session()
        self.out = helpers.fresh_dir(self.id().rsplit(".", 1)[-1])
        self.s = StreamSession(
            self.ses, self.seeder.magnet, str(self.out), prebuffer=self.prebuffer
        )
        self.addCleanup(self.s.close)
        self.assertTrue(wait_until(self.s.has_metadata, 20), "no metadata")
        self.videos = self.s.video_files()
        self.video = self.videos[0]
        self.s.select(self.video)
        self.seed = self.seeder.data(self.files[0][0])
        self.path = self.out / self.seeder.name / self.files[0][0]
        self.counts = {"reannounce": 0, "recheck": 0, "restore": 0}
        self._spy()

    def _spy(self):
        s = self.s
        find, recheck, restore = s._find_peers_again, s._recheck, s._restore_priorities

        def find_spy():
            self.counts["reannounce"] += 1
            find()

        def recheck_spy(reason):
            self.counts["recheck"] += 1
            return recheck(reason)

        def restore_spy():
            self.counts["restore"] += 1
            restore()

        s._find_peers_again, s._recheck = find_spy, recheck_spy
        s._restore_priorities = restore_spy

    def poll(self, seconds, until=lambda: False):
        """The player's 500 ms status timer."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.s.check_health()
            self.ses.pop_alerts()
            if until():
                return True
            time.sleep(0.5)
        return bool(until())

    def pct(self):
        return self.s.stats()["downloaded_pct"]

    def read_ok(self, offset, length=64 * 1024, timeout=90):
        """read() on a server-like thread (health checks keep running)."""
        result = {}

        def run():
            try:
                result["data"] = self.s.read(offset, length)
            except Exception as exc:  # noqa: BLE001
                result["error"] = repr(exc)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.poll(timeout, until=lambda: not t.is_alive())
        self.assertFalse(t.is_alive(), f"read({offset}) still waiting")
        self.assertNotIn("error", result)
        data = result["data"]
        self.assertTrue(data, f"read({offset}) returned nothing")
        return data == self.seed[offset : offset + len(data)]


@helpers.slow
class StallRecovery(SeededStream):
    rate = 1 * MB

    def test_normal_whole_file_no_recovery_actions(self):
        self.rate = 3 * MB
        self.seeder.set_rate(3 * MB)
        self.counts["reannounce"] = 0  # select() may call it legitimately
        offset, good = 0, True
        while offset < self.video.size:
            data = self.s.read(offset, 1 * MB)
            good &= data == self.seed[offset : offset + len(data)]
            offset += len(data)
            self.s.check_health()
        self.poll(2)
        self.assertTrue(good, "wrong bytes read")
        self.assertEqual(self.counts, {"reannounce": 0, "recheck": 0, "restore": 0})
        self.assertEqual(self.s.problem, "")

    def test_paused_behind_our_back_resumes(self):
        self.assertTrue(self.read_ok(0))
        self.assertTrue(self.poll(30, until=lambda: self.pct() > 20))
        self.s.handle.pause()
        self.poll(1)
        before = self.pct()
        paused = lambda: self.s.handle.status().flags & lt.torrent_flags.paused  # noqa: E731
        self.assertTrue(self.poll(15, until=lambda: not paused()), "never resumed")
        self.poll(4)
        self.assertGreater(self.pct(), before, "no data after resuming")
        self.assertTrue(self.read_ok(self.video.size - 64 * 1024 - 5))

    def test_zeroed_priorities_restored(self):
        self.assertTrue(self.read_ok(0))
        self.assertTrue(self.poll(30, until=lambda: self.pct() > 20))
        self.s.handle.prioritize_files([0])
        # No health checks meanwhile: let the seed drop us like it would
        wait_until(
            lambda: (
                self.s.handle.status().is_finished
                and self.s.handle.status().num_peers == 0
            ),
            30,
            0.5,
        )
        before = self.pct()
        restored = self.poll(
            20, until=lambda: self.s.handle.get_file_priorities()[0] == 7
        )
        self.assertTrue(restored, "file priority not restored")
        self.poll(5)
        self.assertGreater(self.pct(), before)
        self.assertTrue(self.read_ok(self.video.size // 2 + 12345))

    def test_data_cut_short_on_disk_is_rechecked(self):
        self.assertTrue(self.read_ok(0))
        self.assertTrue(self.poll(30, until=lambda: self.pct() > 40))
        self.s.handle.pause()
        time.sleep(1.5)  # no health checks: they'd resume it
        with open(self.path, "r+b") as fh:
            fh.truncate(1 * MB)
        info = self.s._torrent_info()
        have = [
            p
            for p in range(info.num_pieces())
            if self.s.handle.have_piece(p) and p * info.piece_length() > 2 * MB
        ]
        self.assertTrue(have)
        target = have[len(have) // 2] * info.piece_length() + 1000
        self.assertTrue(self.read_ok(target))
        self.assertGreaterEqual(self.counts["recheck"], 1)

    def test_complete_file_deleted_is_rechecked(self):
        self.rate = 3 * MB
        self.seeder.set_rate(3 * MB)
        self.assertTrue(self.poll(60, until=lambda: self.pct() >= 100))
        self.s.handle.pause()
        time.sleep(1.5)
        os.remove(self.path)
        self.s.handle.resume()
        self.assertTrue(self.read_ok(self.video.size // 3 + 777))
        self.assertGreaterEqual(self.counts["recheck"], 1)

    def test_read_only_file_recovers(self):
        self.assertTrue(self.read_ok(0))
        self.assertTrue(self.poll(30, until=lambda: self.pct() > 20))
        self.s.handle.pause()
        time.sleep(1.5)
        os.chmod(self.path, stat.S_IREAD)
        self.addCleanup(os.chmod, self.path, stat.S_IREAD | stat.S_IWRITE)
        self.s.handle.resume()
        self.poll(15)
        os.chmod(self.path, stat.S_IREAD | stat.S_IWRITE)
        before = self.pct()
        self.poll(25, until=lambda: self.s.problem == "" and self.pct() > before + 5)
        self.assertEqual(self.s.handle.status().errc.value(), 0)
        self.assertGreater(self.pct(), before)
        self.assertTrue(self.read_ok(self.video.size - 64 * 1024 - 5))


@helpers.slow
class SharedBoundaryPiece(SeededStream):
    """Episodes share 2 MB boundary pieces; the seeder is slow (400 KB/s)."""

    files = tuple((f"ep{i}.mkv", int(10.5 * MB)) for i in (1, 2, 3))
    rate = 400 * 1024
    piece = 2 * MB
    prebuffer = 1 * MB

    def _wait_boundary_half_done(self):
        info = self.s._torrent_info()
        ep1 = self.videos[0]
        boundary = info.map_file(ep1.index, ep1.size - 1, 1).piece

        def partial():
            for entry in self.s.handle.get_download_queue():
                if entry["piece_index"] == boundary:
                    done = sum(b["state"] >= 2 for b in entry["blocks"])
                    return 16 < done < len(entry["blocks"]) - 8
            return False

        self.assertTrue(wait_until(partial, 60), "boundary piece never half done")
        return info

    def _watch_errors(self, done, seconds=60):
        errors = set()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            st = self.s.handle.status()
            if st.errc.value():
                errors.add(st.errc.message())
            self.s.check_health()
            self.ses.pop_alerts()
            if done():
                break
            time.sleep(0.25)
        return errors

    def test_select_next_episode_mid_boundary_piece(self):
        self._wait_boundary_half_done()
        ep2 = self.videos[1]
        self.s.select(ep2)
        errors = self._watch_errors(lambda: self.s.prebuffer_status()[2])
        self.assertEqual(errors, set(), "torrent error (file_too_short?)")
        self.assertTrue(self.s.prebuffer_status()[2], "ep2 prebuffer never ready")
        data = self.s.read(0, 64 * 1024)
        self.assertEqual(data, self.seeder.data("ep2.mkv")[: len(data)])

    def test_prefetch_next_episode_mid_boundary_piece(self):
        info = self._wait_boundary_half_done()
        ep2 = self.videos[1]
        self.s.prefetch(ep2)
        first = info.map_file(ep2.index, 0, 1).piece
        errors = self._watch_errors(lambda: self.s.handle.have_piece(first))
        self.assertEqual(errors, set(), "torrent error (file_too_short?)")
        self.assertTrue(self.s.handle.have_piece(first), "ep2 start never fetched")
        data = self.s.read(0, 64 * 1024)
        self.assertEqual(data, self.seeder.data("ep1.mkv")[: len(data)])


@helpers.slow
class ReadsEnd(SeededStream):
    files = (("ep1.mkv", 24 * MB), ("ep2.mkv", 24 * MB))
    rate = 1 * MB

    def _stuck_read(self, offset):
        res = {}

        def run():
            try:
                self.s.read(offset, 256 * 1024)
                res["r"] = "returned"
            except StreamClosedError:
                res["r"] = "closed"

        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(0.5)
        return t, res

    def test_switch_ends_pending_read(self):
        t, res = self._stuck_read(20 * MB)
        self.s.select(self.videos[1])
        t.join(5)
        self.assertFalse(t.is_alive(), "read of the old episode still waiting")
        self.assertEqual(res.get("r"), "closed")

    def test_close_ends_pending_reads(self):
        threads = [self._stuck_read(off)[0] for off in (12 * MB, 18 * MB, 22 * MB)]
        self.s.close()
        for t in threads:
            t.join(10)
        self.assertEqual([t.is_alive() for t in threads], [False] * 3)
        with self.assertRaises(StreamClosedError):
            self.s.read(0, 10)


@helpers.slow
class RapidSeeksOverHttp(SeededStream):
    """VLC drops the connection and opens a new one on every seek."""

    files = (("ep1.mkv", 48 * MB),)
    rate = 2 * MB
    piece = 1 * MB

    def test_rapid_seeks(self):
        srv = StreamServer()
        self.addCleanup(srv.shutdown)
        path = urllib.parse.urlparse(srv.register(self.s)).path
        size = self.video.size

        def connect(start):
            sk = socket.create_connection(("127.0.0.1", srv.port))
            head = f"GET {path} HTTP/1.1\r\nHost: x\r\nRange: bytes={start}-\r\n"
            sk.sendall(head.encode() + b"\r\n")
            return sk

        def first_body(sk, timeout=40):
            sk.settimeout(timeout)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sk.recv(65536)
                self.assertTrue(chunk, "closed before headers")
                buf += chunk
            head, body = buf.split(b"\r\n\r\n", 1)
            self.assertIn(b" 206 ", head.split(b"\r\n", 1)[0])
            while len(body) < 4096:
                chunk = sk.recv(65536)
                self.assertTrue(chunk, "closed without body")
                body += chunk
            return body

        sk = connect(0)
        self.assertEqual(first_body(sk)[:4096], self.seed[:4096])
        times = []
        for fracs in ((0.20, 0.40, 0.60, 0.85), (0.15, 0.35, 0.70, 0.92)):
            for frac in fracs:
                sk.close()
                target = int(size * frac) // 4096 * 4096
                t = time.monotonic()
                sk = connect(target)
                if frac != fracs[-1]:
                    time.sleep(0.3)  # an intermediate seek: given up at once
                    continue
                body = first_body(sk)
                times.append(time.monotonic() - t)
                self.assertEqual(body[:4096], self.seed[target : target + 4096])
        sk.close()
        print(f"\n    final-seek first bytes: {[round(x, 2) for x in times]} s")
        srv.unregister(self.s)
        handlers = lambda: sum(  # noqa: E731
            1 for t in threading.enumerate() if "process_request" in t.name
        )
        self.assertTrue(wait_until(lambda: handlers() == 0, 10), "handlers left")


if __name__ == "__main__":
    unittest.main()
