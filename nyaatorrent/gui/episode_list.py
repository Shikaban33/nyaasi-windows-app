"""A result card's episode list: the torrent's video files, click one to watch it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from nyaatorrent.backend.library import is_finished, torrent_key
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.gui.utils import episode_label, format_time, plain_tooltip
from nyaatorrent.gui.widgets import ElidingLabel
from nyaatorrent.streaming.engine import VideoFile
from nyaatorrent.streaming.episodes import list_episodes

ROW_HEIGHT = 34

# Torrent key -> episodes, so reopening a list (or the same torrent in another
# search) doesn't ask Nyaa again
_cache: dict[str, list[VideoFile]] = {}


class _Signals(QObject):
    done = Signal(int, object, str)  # request id, episodes or None, error message


class _Fetch(QRunnable):
    def __init__(
        self, request_id: int, result: SearchResult, cache_dir: Path, signals: _Signals
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._result = result
        self._cache_dir = cache_dir
        self._signals = signals

    def run(self) -> None:
        episodes, error = None, ""
        try:
            episodes = list_episodes(self._result, self._cache_dir)
        except Exception as exc:
            # Not only OSError: e.g. http.client.IncompleteRead on a dropped
            # connection. Uncaught, the list would say "Getting..." forever
            # with no way to try again.
            error = f"Couldn't get the episode list: {exc}"
        try:
            self._signals.done.emit(self._request_id, episodes, error)
        except RuntimeError:
            pass  # the card was deleted meanwhile


def _size(size: int) -> str:
    gib = size / 1024**3
    return f"{gib:.1f} GB" if gib >= 1 else f"{size / 1024**2:.0f} MB"


class EpisodeList(QFrame):
    """Fetches the torrent's file list from Nyaa and lists its episodes.

    `progress` is the torrent's saved progress (Library.last_watched), used
    to mark the last watched episode; `on_play(path)` starts an episode.
    """

    def __init__(
        self,
        result: SearchResult,
        cache_dir: Path,
        progress: dict[str, Any] | None,
        on_play: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._result = result
        self._key = torrent_key(result.magnet)
        self._cache_dir = cache_dir
        self._progress = progress
        self._on_play = on_play
        self._request_id = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(8)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)

        status = QHBoxLayout()
        status.setSpacing(8)
        self.status_label = QLabel()
        self.status_label.setObjectName("hint")
        self.status_label.setWordWrap(True)
        status.addWidget(self.status_label, stretch=1)
        self.retry_btn = QPushButton("Try again")
        self.retry_btn.setFixedHeight(32)
        self.retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_btn.clicked.connect(self.load)
        status.addWidget(self.retry_btn)
        layout.addLayout(status)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(2)
        layout.addLayout(self.rows)

        if self._key in _cache:
            self._show(_cache[self._key])
        else:
            self.load()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()  # clicks here must not fold the card's details

    def load(self) -> None:
        self._request_id += 1
        self.retry_btn.hide()
        self.status_label.setText("Getting the episode list from Nyaa...")
        # The signals object belongs to the fetch, not to this list: the list
        # can be deleted (search again, card closed) while the fetch runs, and
        # emitting from a worker thread on an object being deleted is a crash.
        # Qt drops the connection when the list goes away.
        signals = _Signals()
        signals.done.connect(self._on_done)
        QThreadPool.globalInstance().start(
            _Fetch(self._request_id, self._result, self._cache_dir, signals)
        )

    def _on_done(self, request_id: int, episodes: object, error: str) -> None:
        if request_id != self._request_id:
            return
        if error:
            self.status_label.setText(error)
            self.retry_btn.show()
            return
        _cache[self._key] = episodes
        self._show(episodes)

    def _show(self, episodes: list[VideoFile]) -> None:
        self.retry_btn.hide()
        if not episodes:
            self.status_label.setText("There are no video files in this torrent.")
            return
        if len(episodes) == 1:
            self.status_label.setText(
                "Just one video in this torrent: press Watch to play it."
            )
            return
        self.status_label.setText(f"{len(episodes)} episodes")
        for episode in episodes:
            self.rows.addWidget(self._row(episode))

    def _row(self, episode: VideoFile) -> QPushButton:
        saved = self._progress
        current = bool(saved) and saved["episode"] == episode.path
        watched = current and is_finished(saved)
        if not current:
            status = ""
        elif watched:
            status = "✓ Watched"
        else:
            status = f"at {format_time(saved['position'])}"

        row = QPushButton()
        row.setObjectName("episode")
        row.setProperty("current", current)
        row.setFixedHeight(ROW_HEIGHT)
        row.setCursor(Qt.CursorShape.PointingHandCursor)
        row.setToolTip(plain_tooltip(f"Watch {episode.path}"))
        row.clicked.connect(lambda: self._on_play(episode.path))

        line = QHBoxLayout(row)
        line.setContentsMargins(10, 0, 10, 0)
        line.setSpacing(10)
        name = ElidingLabel(f"▶   {episode_label(episode.name)}")
        name.setObjectName("episodeName")
        name.setProperty("watched", watched)
        line.addWidget(name, stretch=1)
        if status:
            status_label = QLabel(status)
            status_label.setObjectName("episodeStatus")
            status_label.setProperty("watched", watched)
            line.addWidget(status_label)
        size = QLabel(_size(episode.size))
        size.setObjectName("episodeMeta")
        line.addWidget(size)
        for label in row.findChildren(QLabel):
            # Clicks on the text go to the row button
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        return row
