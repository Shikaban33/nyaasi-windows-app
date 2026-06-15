from __future__ import annotations

import os
import shutil
import time
import traceback
from collections import deque
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

from project.backend.nyaasi_handler import search_by_category
from project.backend.torrent_service import (
    DownloadCancelledError,
    TorrentService,
)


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
        self, task_id: object, cat_id: int, sub_id: int, keyword: str, limit: int
    ) -> None:
        super().__init__("search", task_id)
        self.cat_id = cat_id
        self.sub_id = sub_id
        self.keyword = keyword
        self.limit = limit

    def run(self) -> None:
        self.signals.started.emit(self.task_type, self.task_id)
        try:
            result = search_by_category(
                self.cat_id,
                self.sub_id,
                self.keyword,
                limit=self.limit,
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
        timeout: int = 600,
        metadata_timeout: int = 120,
    ) -> None:
        super().__init__("download", task_id)
        self.torrent_service = torrent_service
        self.magnet = magnet
        self.save_path = save_path
        self.timeout = timeout
        self.metadata_timeout = metadata_timeout

    def run(self) -> None:
        self.signals.started.emit(self.task_type, self.task_id)
        torrent_id = None
        started = time.monotonic()
        metadata_deadline = started + min(self.timeout, self.metadata_timeout)

        try:
            torrent_id = self.torrent_service.add_magnet(self.magnet, self.save_path)
            self.emit_progress({"status": "queued", "torrent_id": torrent_id})

            while True:
                if time.monotonic() > metadata_deadline:
                    raise TimeoutError("Metadata timeout")
                if self.torrent_service.has_metadata(torrent_id):
                    break
                status = self.torrent_service.status(torrent_id)
                self.emit_progress(
                    {
                        "status": "fetching_metadata",
                        "torrent_id": torrent_id,
                        "name": status.get("name", "Unknown"),
                    }
                )
                time.sleep(0.25)

            meta = self.torrent_service.metadata(torrent_id)
            total_size = meta["total_size"]
            name = meta["name"]

            while True:
                if time.monotonic() - started > self.timeout:
                    raise TimeoutError("Download timeout")

                st = self.torrent_service.status(torrent_id)
                if st["state"] == 5 or st["is_seeding"]:
                    break

                downloaded = st["total_done"]
                rate = st["download_rate"]
                if rate > 0 and total_size >= downloaded:
                    eta_seconds = (total_size - downloaded) / rate
                    eta = f"{int(eta_seconds // 60)}m {int(eta_seconds % 60)}s"
                else:
                    eta = "∞"

                self.emit_progress(
                    {
                        "status": "downloading",
                        "torrent_id": torrent_id,
                        "name": name,
                        "progress": st["progress"],
                        "speed": rate / 1024 / 1024,
                        "peers": st["num_peers"],
                        "downloaded": downloaded / 1024 / 1024,
                        "total": total_size / 1024 / 1024 if total_size else 0.0,
                        "eta": eta,
                    }
                )
                time.sleep(0.5)

            self.torrent_service.mark_complete(torrent_id)
            result_path = self.torrent_service.result_path(torrent_id)

            self.emit_progress(
                {
                    "status": "complete",
                    "torrent_id": torrent_id,
                    "name": name,
                    "path": result_path,
                }
            )
            self.emit_result(
                {
                    "torrent_id": torrent_id,
                    "name": name,
                    "path": result_path,
                }
            )

        except DownloadCancelledError as exc:
            self.emit_error(str(exc))
            if torrent_id:
                try:
                    path = self.torrent_service.result_path(torrent_id)
                    self.torrent_service.remove(torrent_id)
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    elif os.path.isfile(path):
                        os.remove(path)
                except Exception:
                    pass
        except Exception as exc:
            self.emit_error(
                "".join(traceback.format_exception_only(type(exc), exc)).strip()
            )
            if torrent_id:
                try:
                    self.torrent_service.cancel(torrent_id)
                except Exception:
                    pass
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
        self._download_task_to_torrent: dict[object, str] = {}

        self._download_running: dict[object, DownloadJob] = {}
        self._download_pending: deque[tuple[object, str, str, int]] = deque()
        self._download_max_concurrent = 2

    def submit_search(
        self, task_id: object, cat_id: int, sub_id: int, keyword: str, limit: int
    ) -> None:
        job = SearchJob(task_id, cat_id, sub_id, keyword, limit)
        self._start_job(self.search_pool, job)

    def submit_delete(self, task_id: object, target: str) -> None:
        job = DeleteJob(task_id, target)
        self._start_job(self.delete_pool, job)

    def submit_download(
        self, task_id: object, magnet: str, save_path: str, timeout: int = 600
    ) -> None:
        self._download_pending.append((task_id, magnet, save_path, timeout))
        self._dispatch_downloads()

    def set_max_concurrent_downloads(self, value: int) -> None:
        self._download_max_concurrent = max(1, int(value))
        self._dispatch_downloads()

    def cancel_download(self, task_id: object) -> None:
        pending = deque()
        removed_pending = False

        while self._download_pending:
            item = self._download_pending.popleft()
            if item[0] == task_id:
                removed_pending = True
                self.task_error.emit("download", task_id, "Cancelled")
                self.task_finished.emit("download", task_id)
                continue
            pending.append(item)

        self._download_pending = pending

        if removed_pending:
            return

        torrent_id = self._download_task_to_torrent.get(task_id)
        if torrent_id:
            self.torrent_service.cancel(torrent_id)

    def shutdown(self) -> None:
        self.torrent_service.shutdown()

    def _dispatch_downloads(self) -> None:
        while (
            len(self._download_running) < self._download_max_concurrent
            and self._download_pending
        ):
            task_id, magnet, save_path, timeout = self._download_pending.popleft()
            job = DownloadJob(
                task_id,
                self.torrent_service,
                magnet,
                save_path,
                timeout=timeout,
            )
            self._download_running[task_id] = job
            self._start_job(self.download_pool, job)

    def _start_job(self, pool: QThreadPool, job: BaseTask) -> None:
        self._active[job.task_id] = {"type": job.task_type, "job": job}

        job.signals.started.connect(self.task_started)
        job.signals.progress.connect(self._on_progress)
        job.signals.result.connect(self.task_result)
        job.signals.error.connect(self.task_error)
        job.signals.finished.connect(self._on_finished)
        job.signals.finished.connect(self.task_finished)

        pool.start(job)

    def _on_progress(self, task_type: str, task_id: object, payload: dict) -> None:
        if task_type == "download":
            torrent_id = payload.get("torrent_id")
            if torrent_id:
                self._download_task_to_torrent[task_id] = torrent_id
        self.task_progress.emit(task_type, task_id, payload)

    def _on_finished(self, task_type: str, task_id: object) -> None:
        self._active.pop(task_id, None)

        if task_type == "download":
            self._download_task_to_torrent.pop(task_id, None)
            self._download_running.pop(task_id, None)
            QTimer.singleShot(0, self._dispatch_downloads)
