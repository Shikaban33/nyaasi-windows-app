"""Background jobs (search, download, delete) run on Qt thread pools."""

from __future__ import annotations

import os
import shutil
import threading
import time
import traceback
from collections import deque
from typing import Any

import libtorrent as lt
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

from nyaatorrent.backend.search import search
from nyaatorrent.backend.torrent_service import DownloadCancelledError, TorrentService
from nyaatorrent.gui.utils import format_eta


class TaskSignals(QObject):
    started = Signal(str, object)
    progress = Signal(str, object, dict)
    result = Signal(str, object, object)
    error = Signal(str, object, str)
    finished = Signal(str, object)


class BaseTask(QRunnable):
    def __init__(self, task_type: str, task_id: object) -> None:
        super().__init__()
        self.task_type = task_type
        self.task_id = task_id
        self.signals = TaskSignals()
        self.setAutoDelete(True)

    def emit_progress(self, payload: dict) -> None:
        self.signals.progress.emit(self.task_type, self.task_id, payload)

    def emit_result(self, result: object) -> None:
        self.signals.result.emit(self.task_type, self.task_id, result)

    def emit_error(self, msg: str) -> None:
        self.signals.error.emit(self.task_type, self.task_id, msg)


class SearchJob(BaseTask):
    def __init__(
        self,
        task_id: object,
        cat_id: int,
        sub_id: int,
        keyword: str,
        limit: int,
        filters: int = 0,
    ) -> None:
        super().__init__("search", task_id)
        self.filters = filters
        self.cat_id = cat_id
        self.sub_id = sub_id
        self.keyword = keyword
        self.limit = limit

    def run(self) -> None:
        self.signals.started.emit(self.task_type, self.task_id)
        try:
            result = search(
                self.cat_id,
                self.sub_id,
                self.keyword,
                limit=self.limit,
                filters=self.filters,
            )
            self.emit_result(result)
        except Exception as exc:
            self.emit_error(str(exc))
        finally:
            self.signals.finished.emit(self.task_type, self.task_id)


class DeleteJob(BaseTask):
    def __init__(self, task_id: object, target: str) -> None:
        super().__init__("delete", task_id)
        self.target = target

    def run(self) -> None:
        self.signals.started.emit(self.task_type, self.task_id)
        try:
            if os.path.isdir(self.target):
                shutil.rmtree(self.target)
            elif os.path.isfile(self.target):
                os.remove(self.target)
            else:
                raise FileNotFoundError(self.target)
            self.emit_result({"target": self.target})
        except Exception as exc:
            self.emit_error(str(exc))
        finally:
            self.signals.finished.emit(self.task_type, self.task_id)


class DownloadJob(BaseTask):
    def __init__(
        self,
        task_id: object,
        torrent_service: TorrentService,
        magnet: str,
        save_path: str,
        metadata_timeout: int = 120,
    ) -> None:
        super().__init__("download", task_id)
        self.torrent_service = torrent_service
        self.magnet = magnet
        self.save_path = save_path
        self.metadata_timeout = metadata_timeout
        self._cancel_requested = threading.Event()
        self._stop_requested = threading.Event()  # app closing: keep the files
        self._paused = threading.Event()
        # Resumed while all download slots are taken: kept paused (shown as
        # queued) until one is free, see TaskManager._dispatch_downloads
        self._held = threading.Event()
        self._last_payload: dict | None = None

    def request_cancel(self) -> None:
        """Ask the job to stop and delete the partial files; safe to call from
        any thread at any time."""
        self._cancel_requested.set()

    def request_stop(self) -> None:
        """Stop without deleting anything (the app is closing)."""
        self._stop_requested.set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def set_held(self, held: bool) -> None:
        if held:
            self._held.set()
        else:
            self._held.clear()

    def _wants_pause(self) -> bool:
        return self._paused.is_set() or self._held.is_set()

    def _sync_pause(self, torrent_id: str, applied: bool) -> bool:
        """Apply a pause/resume request to the torrent; returns the new state."""
        # Waiting for a slot doesn't stop one that is being watched: paused, it
        # has no peers and the player would wait for good (a pause by the user
        # still applies)
        wanted = self._paused.is_set() or (
            self._held.is_set() and not self.torrent_service.is_watched(torrent_id)
        )
        if wanted != applied:
            self.torrent_service.set_paused(torrent_id, wanted)
        return wanted

    def _emit_changed(self, payload: dict) -> None:
        """emit_progress, but not the same report again (paused and waiting
        ones would otherwise repaint their row 4 times a second)."""
        if payload != self._last_payload:
            self._last_payload = payload
            self.emit_progress(payload)

    def _emit_waiting(self, torrent_id: str, progress: float | None) -> None:
        payload: dict[str, Any] = {
            "status": "paused" if self._paused.is_set() else "queued",
            "torrent_id": torrent_id,
        }
        if progress is not None and self._paused.is_set():
            payload["progress"] = progress
        self._emit_changed(payload)

    @staticmethod
    def _raise_if_failed(status: dict) -> None:
        if status.get("error"):
            raise RuntimeError(f"Download stopped: {status['error']}")

    def _check_cancelled(self) -> None:
        if self._cancel_requested.is_set():
            raise DownloadCancelledError("Download cancelled by user")
        if self._stop_requested.is_set():
            # A torrent added after TorrentService.shutdown() (still in
            # add_magnet then) sits in the paused session: without this the
            # job would wait out its metadata timeout, or forever if paused,
            # and the app couldn't exit (thread pools wait for their jobs).
            raise DownloadCancelledError("App closing")

    def run(self) -> None:
        self.signals.started.emit(self.task_type, self.task_id)
        torrent_id = None
        metadata_deadline = time.monotonic() + self.metadata_timeout

        try:
            self._check_cancelled()
            # Added paused when it should be: it never connects meanwhile
            paused = self._wants_pause()
            torrent_id = self.torrent_service.add_magnet(
                self.magnet, self.save_path, paused=paused
            )
            self._emit_changed({"status": "queued", "torrent_id": torrent_id})

            while not self.torrent_service.has_metadata(torrent_id):
                self._check_cancelled()
                paused = self._sync_pause(torrent_id, paused)
                if paused:
                    # No timeout while paused
                    metadata_deadline = time.monotonic() + self.metadata_timeout
                    self._emit_waiting(torrent_id, None)
                    time.sleep(0.25)
                    continue
                if time.monotonic() > metadata_deadline:
                    raise TimeoutError("Metadata timeout (no peers found)")
                status = self.torrent_service.status(torrent_id)
                self._raise_if_failed(status)
                self._emit_changed(
                    {
                        "status": "fetching_metadata",
                        "torrent_id": torrent_id,
                        "name": status["name"],
                    }
                )
                time.sleep(0.25)

            meta = self.torrent_service.metadata(torrent_id)
            total_size = meta["total_size"]
            name = meta["name"]

            while True:
                self._check_cancelled()
                paused = self._sync_pause(torrent_id, paused)
                st = self.torrent_service.status(torrent_id)
                if st["is_finished"]:
                    break
                self._raise_if_failed(st)
                if paused:
                    self._emit_waiting(torrent_id, st["progress"])
                    time.sleep(0.25)
                    continue
                if st["state"] == lt.torrent_status.checking_resume_data:
                    # Reads 0% for a moment: don't flash the bar back to 0
                    time.sleep(0.1)
                    continue

                downloaded = st["total_done"]
                rate = st["download_rate"]
                if rate > 0 and total_size >= downloaded:
                    eta = format_eta((total_size - downloaded) / rate)
                else:
                    eta = "∞"

                self._emit_changed(
                    {
                        "status": "downloading",
                        "torrent_id": torrent_id,
                        "name": name,
                        "progress": st["progress"],
                        "speed": rate / 1024 / 1024,
                        "peers": st["num_peers"],
                        "downloaded": downloaded / 1024 / 1024,
                        "total": total_size / 1024 / 1024,
                        "eta": eta,
                    }
                )
                time.sleep(0.5)

            self.torrent_service.mark_complete(torrent_id)
            result_path = self.torrent_service.result_path(torrent_id)
            payload = {"torrent_id": torrent_id, "name": name, "path": result_path}
            self.emit_progress({"status": "complete", **payload})
            self.emit_result(payload)
            # Stop the torrent once it is done so libtorrent releases its file
            # handles; otherwise Windows refuses to move or delete the files.
            # Someone watching it: wait until they stop.
            while self.torrent_service.is_watched(torrent_id):
                if self._stop_requested.is_set() or self._cancel_requested.is_set():
                    break
                time.sleep(0.5)
            self.torrent_service.remove(torrent_id)

        except Exception as exc:
            if self._stop_requested.is_set():
                # The app is closing: leave the files to continue next time
                if torrent_id:
                    self.torrent_service.remove(torrent_id)
            elif isinstance(exc, DownloadCancelledError):
                self.emit_error(str(exc))
                if torrent_id:
                    # libtorrent deletes only this torrent's own (partial) files.
                    self.torrent_service.remove(torrent_id, delete_files=True)
            else:
                self.emit_error(
                    "".join(traceback.format_exception_only(type(exc), exc)).strip()
                )
                if torrent_id:
                    self.torrent_service.remove(torrent_id)
        finally:
            self.signals.finished.emit(self.task_type, self.task_id)


class TaskManager(QObject):
    task_started = Signal(str, object)
    task_progress = Signal(str, object, dict)
    task_result = Signal(str, object, object)
    task_error = Signal(str, object, str)
    task_finished = Signal(str, object)

    def __init__(self, torrent_service: TorrentService) -> None:
        super().__init__()
        self.torrent_service = torrent_service

        self.search_pool = QThreadPool()
        self.search_pool.setMaxThreadCount(2)

        self.download_pool = QThreadPool()
        self.download_pool.setMaxThreadCount(32)

        self.delete_pool = QThreadPool()
        self.delete_pool.setMaxThreadCount(2)

        self._active: dict[object, dict[str, Any]] = {}

        self._download_running: dict[object, DownloadJob] = {}
        self._download_pending: deque[tuple[object, str, str]] = deque()
        self._download_max_concurrent = 2
        # Paused downloads (running or still queued) don't take a slot
        self._download_paused: set[object] = set()
        # Running, unpaused downloads in the order they got going: the first
        # max_concurrent download, the rest are held (resumed while every
        # slot was taken, or the limit was lowered) until a slot frees up
        self._download_order: list[object] = []
        # Finished downloading (kept only while someone watches it): no slot
        self._download_done: set[object] = set()

    def submit_search(
        self,
        task_id: object,
        cat_id: int,
        sub_id: int,
        keyword: str,
        limit: int,
        filters: int = 0,
    ) -> None:
        job = SearchJob(task_id, cat_id, sub_id, keyword, limit, filters)
        self._start_job(self.search_pool, job)

    def submit_delete(self, task_id: object, target: str) -> None:
        job = DeleteJob(task_id, target)
        self._start_job(self.delete_pool, job)

    def submit_download(
        self, task_id: object, magnet: str, save_path: str, paused: bool = False
    ) -> None:
        if paused:
            self._download_paused.add(task_id)
        self._download_pending.append((task_id, magnet, save_path))
        self._dispatch_downloads()

    def set_download_paused(self, task_id: object, paused: bool) -> None:
        """Pause or resume a download (queued ones wait until resumed)."""
        if paused:
            self._download_paused.add(task_id)
        else:
            self._download_paused.discard(task_id)
        job = self._download_running.get(task_id)
        if job:
            job.set_paused(paused)
            if not paused and task_id not in self._download_order:
                self._download_order.append(task_id)  # last in line
        self._dispatch_downloads()

    def set_max_concurrent_downloads(self, value: int) -> None:
        self._download_max_concurrent = max(1, int(value))
        self.torrent_service.set_active_downloads(self._download_max_concurrent)
        self._dispatch_downloads()

    def cancel_download(self, task_id: object) -> None:
        for item in self._download_pending:
            if item[0] == task_id:
                self._download_pending.remove(item)
                self.task_error.emit("download", task_id, "Cancelled")
                self.task_finished.emit("download", task_id)
                return

        job = self._download_running.get(task_id)
        if job:
            job.request_cancel()

    def shutdown(self, timeout_ms: int = 3000) -> None:
        self._download_pending.clear()
        # Before the jobs stop (and take their torrents out of the session)
        self.torrent_service.save_resume_data()
        for job in self._download_running.values():
            job.request_stop()  # unfinished downloads continue next time
        self.torrent_service.shutdown()
        for pool in (self.download_pool, self.search_pool, self.delete_pool):
            pool.waitForDone(timeout_ms)

    def _dispatch_downloads(self) -> None:
        while True:
            self._download_order = [
                task_id
                for task_id in self._download_order
                if task_id in self._download_running
                and task_id not in self._download_paused
                and task_id not in self._download_done
            ]
            busy = len(self._download_order)
            # Paused ones start at once (added, but paused: they take no slot),
            # so cancelling one still cleans up its partial files
            waiting = next(
                (i for i in self._download_pending if i[0] in self._download_paused),
                None,
            )
            if waiting is None and busy < self._download_max_concurrent:
                waiting = next(iter(self._download_pending), None)
            if waiting is None:
                break
            self._download_pending.remove(waiting)
            task_id, magnet, save_path = waiting
            job = DownloadJob(task_id, self.torrent_service, magnet, save_path)
            job.set_paused(task_id in self._download_paused)
            job.signals.result.connect(self._on_download_result)
            self._download_running[task_id] = job
            if task_id not in self._download_paused:
                self._download_order.append(task_id)
            self._start_job(self.download_pool, job)
        for index, task_id in enumerate(self._download_order):
            self._download_running[task_id].set_held(
                index >= self._download_max_concurrent
            )

    def _on_download_result(self, _task_type: str, task_id: object, _r: object) -> None:
        self._download_done.add(task_id)
        self._dispatch_downloads()

    def _start_job(self, pool: QThreadPool, job: BaseTask) -> None:
        self._active[job.task_id] = {"type": job.task_type, "job": job}

        job.signals.started.connect(self.task_started)
        job.signals.progress.connect(self.task_progress)
        job.signals.result.connect(self.task_result)
        job.signals.error.connect(self.task_error)
        job.signals.finished.connect(self._on_finished)
        job.signals.finished.connect(self.task_finished)

        pool.start(job)

    def _on_finished(self, task_type: str, task_id: object) -> None:
        self._active.pop(task_id, None)

        if task_type == "download":
            self._download_running.pop(task_id, None)
            self._download_paused.discard(task_id)
            self._download_done.discard(task_id)
            QTimer.singleShot(0, self._dispatch_downloads)
