"""Downloads through TaskManager + TorrentService from a local seeder
(slow: NYAATORRENT_SLOW=1).

Covers: pause stops the data and resume continues it; closing mid-download
keeps the partial file and resume data, and a restart continues from it
(not from 0) and finishes with the right bytes; the concurrent-download limit
holds the extra job "queued" (also one resumed while all slots are taken); a
download added paused never connects; a disk error ends the job with an error
instead of hanging; watching a running download (borrow + shared
StreamSession) leaves its file priorities alone and the torrent stays until
the stream closes; borrow() answers None for a link that is no magnet.
"""

import unittest
from functools import partial

import helpers
import libtorrent as lt
from helpers import MB
from helpers.qt import pump, qt_app, wait_for
from helpers.seeder import LocalSeeder, offline_service

from nyaatorrent.backend import torrent_service
from nyaatorrent.gui.task_manager import TaskManager
from nyaatorrent.streaming.engine import StreamSession


class Jobs:
    """A TaskManager on an offline TorrentService, recording its signals."""

    def __init__(self, max_concurrent=2):
        qt_app()
        self.svc = offline_service(2)
        self.tm = TaskManager(self.svc)
        self.tm.set_max_concurrent_downloads(max_concurrent)
        self.reports: dict[object, list[dict]] = {}
        self.errors: dict[object, str] = {}
        self.done: set[object] = set()
        self.finished: set[object] = set()
        self.tm.task_progress.connect(
            lambda _t, i, p: self.reports.setdefault(i, []).append(dict(p))
        )
        self.tm.task_error.connect(lambda _t, i, m: self.errors.__setitem__(i, m))
        self.tm.task_result.connect(lambda _t, i, _r: self.done.add(i))
        self.tm.task_finished.connect(lambda _t, i: self.finished.add(i))
        self._shut = False

    def last(self, task_id) -> dict:
        return (self.reports.get(task_id) or [{}])[-1]

    def status(self, task_id) -> str | None:
        return self.last(task_id).get("status")

    def progress(self, task_id) -> float:
        for p in reversed(self.reports.get(task_id, [])):
            if "progress" in p and p["progress"] is not None:
                return p["progress"]
        return 0.0

    def shutdown(self):
        if not self._shut:
            self._shut = True
            self.tm.shutdown()
            pump(0.3)


@helpers.slow
class DownloadFlow(unittest.TestCase):
    def setUp(self):
        self.seeder = LocalSeeder(
            name="DlShow", files=(("ep1.mkv", 24 * MB),), rate=3 * MB, seed=3
        )
        self.addCleanup(self.seeder.close)
        self.out = helpers.fresh_dir(self.id().rsplit(".", 1)[-1])

    def test_pause_resume_close_and_restart_continue(self):
        jobs = Jobs()
        self.addCleanup(jobs.shutdown)
        jobs.tm.submit_download(1, self.seeder.magnet, str(self.out))
        self.assertTrue(wait_for(lambda: jobs.progress(1) > 5, 30), jobs.last(1))
        jobs.tm.set_download_paused(1, True)
        self.assertTrue(wait_for(lambda: jobs.status(1) == "paused", 10))
        pump(1.0)
        mark = jobs.svc.session.get_torrents()[0].status().total_wanted_done
        pump(2.0)
        moved = jobs.svc.session.get_torrents()[0].status().total_wanted_done - mark
        self.assertLess(moved, 1 * MB, "data kept coming while paused")
        jobs.tm.set_download_paused(1, False)
        before = jobs.progress(1)
        self.assertTrue(wait_for(lambda: jobs.progress(1) > before + 5, 20))
        self.seeder.set_rate(1 * MB)  # don't let it finish before we close
        jobs.shutdown()
        part = self.out / "DlShow" / "ep1.mkv"
        self.assertTrue(part.exists(), "partial file deleted on close")
        resume = torrent_service.RESUME_DIR / f"{self.seeder.info_hash}.resume"
        self.assertTrue(resume.exists(), "no resume data saved on close")

        # Restart: continues from the resume data and finishes
        self.seeder.set_rate(4 * MB)
        jobs2 = Jobs()
        self.addCleanup(jobs2.shutdown)
        jobs2.tm.submit_download(1, self.seeder.magnet, str(self.out))
        self.assertTrue(wait_for(lambda: 1 in jobs2.done, 60), jobs2.last(1))
        first = next(
            p["progress"]
            for p in jobs2.reports[1]
            if p["status"] == "downloading" and p.get("progress") is not None
        )
        self.assertGreater(first, 5, "restart began from 0: resume data ignored")
        self.assertEqual(part.read_bytes(), self.seeder.data("ep1.mkv"))
        wait_for(lambda: 1 in jobs2.finished, 10)
        self.assertFalse(resume.exists(), "resume data left after completion")

    def test_disk_error_fails_the_job(self):
        jobs = Jobs()
        self.addCleanup(jobs.shutdown)
        # A file where the torrent's folder must go
        (self.out / "DlShow").write_text("x")
        jobs.tm.submit_download(2, self.seeder.magnet, str(self.out))
        ended = wait_for(lambda: 2 in jobs.errors or 2 in jobs.done, 30)
        self.assertTrue(ended, f"job hangs: {jobs.last(2)}")
        self.assertIn(2, jobs.errors)


@helpers.slow
class Queue(unittest.TestCase):
    def setUp(self):
        self.seeders = {
            n: LocalSeeder(name=f"Q{n}", files=((f"{n}.mkv", mb * MB),), rate=2 * MB)
            for n, mb in (("a", 40), ("b", 8), ("c", 8))
        }
        for s in self.seeders.values():
            self.addCleanup(s.close)
        self.out = helpers.fresh_dir("queue")

    def test_limit_holds_extra_and_paused_add_stays_off(self):
        jobs = Jobs(max_concurrent=1)
        self.addCleanup(jobs.shutdown)
        m = {n: s.magnet for n, s in self.seeders.items()}
        jobs.tm.submit_download("a", m["a"], str(self.out))
        jobs.tm.submit_download("b", m["b"], str(self.out))
        jobs.tm.submit_download("c", m["c"], str(self.out), paused=True)
        self.assertTrue(wait_for(lambda: jobs.progress("a") > 1, 20))
        pump(2)
        # Not started at all while the slot is taken (the GUI shows it queued)
        self.assertIn(jobs.status("b"), (None, "queued"))
        self.assertNotIn(
            "downloading", {p["status"] for p in jobs.reports.get("b", [])}
        )
        b = jobs.svc.session.find_torrent(self.seeders["b"].info.info_hashes().v1)
        self.assertFalse(b.is_valid() and b.status().num_peers, "b is downloading")
        self.assertEqual(jobs.status("c"), "paused")
        c = jobs.svc.session.find_torrent(self.seeders["c"].info.info_hashes().v1)
        if c.is_valid():
            self.assertTrue(c.status().flags & lt.torrent_flags.paused)
            self.assertEqual(c.status().num_peers, 0)
        # Resumed while the only slot is taken: held, not started
        jobs.tm.set_download_paused("c", False)
        pump(2)
        self.assertEqual(jobs.status("c"), "queued")


@helpers.slow
class WatchRunningDownload(unittest.TestCase):
    def test_watch_while_downloading(self):
        seeder = LocalSeeder(
            name="WShow",
            files=(("ep1.mkv", 12 * MB), ("ep2.mkv", 12 * MB)),
            rate=3 * MB,
        )
        self.addCleanup(seeder.close)
        out = helpers.fresh_dir("watchdl")
        jobs = Jobs()
        self.addCleanup(jobs.shutdown)
        jobs.tm.submit_download(1, seeder.magnet, str(out))
        self.assertTrue(wait_for(lambda: jobs.status(1) == "downloading", 30))
        borrowed = jobs.svc.borrow(seeder.magnet)
        self.assertIsNotNone(borrowed)
        tid, handle, folder = borrowed
        for link in ("", "not a magnet"):  # no magnet: no download, no error
            self.assertIsNone(jobs.svc.borrow(link), link)
        s = StreamSession(
            jobs.svc.session,
            seeder.magnet,
            folder,
            handle=handle,
            on_close=partial(jobs.svc.give_back, tid),
        )
        self.addCleanup(s.close)
        self.assertTrue(s.shared)
        s.select(s.video_files()[1])
        self.assertTrue(all(p > 0 for p in handle.get_file_priorities()))
        data = s.read(0, 64 * 1024)
        self.assertEqual(data, seeder.data("ep2.mkv")[: len(data)])
        self.assertTrue(wait_for(lambda: jobs.status(1) == "complete", 60))
        pump(1.5)
        self.assertTrue(s.handle.is_valid(), "download removed while watched")
        self.assertNotIn(1, jobs.finished)
        s.close()
        self.assertTrue(wait_for(lambda: 1 in jobs.finished, 10))
        key = seeder.info.info_hashes().v1

        def gone():
            return not jobs.svc.session.find_torrent(key).is_valid()

        self.assertTrue(wait_for(gone, 5))
        self.assertEqual(
            (out / "WShow" / "ep1.mkv").read_bytes(), seeder.data("ep1.mkv")
        )


if __name__ == "__main__":
    unittest.main()
