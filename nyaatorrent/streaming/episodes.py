"""List a torrent's episodes without waiting for peers.

Nyaa serves the .torrent file of every upload, and that file already has the
file list. It is also saved where StreamSession looks for metadata, so
watching an episode afterwards starts without fetching it from peers.
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import libtorrent as lt

from nyaatorrent.backend.models import SearchResult
from nyaatorrent.streaming.engine import METADATA_DIR_NAME, VideoFile, video_files_of

TIMEOUT = 20  # seconds
MAX_TORRENT_BYTES = 20 * 1024 * 1024  # .torrent files are KBs; refuse anything huge
_VIEW_URL_RE = re.compile(r"^(https?://[^/]+)/view/(\d+)")
_NYAA_HOSTS = {"nyaa.si", "sukebei.nyaa.si"}


def _nyaa_https(url: str) -> str | None:
    """`url` as https if it points at Nyaa itself; None for any other host
    (the link comes from scraped data: never fetch from elsewhere)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in _NYAA_HOSTS:
        return None
    return parsed._replace(scheme="https", netloc=parsed.hostname).geturl()


def torrent_url(result: SearchResult) -> str | None:
    """The .torrent link: the search's download_url, or derived from the page
    URL ("https://nyaa.si/view/123" -> ".../download/123.torrent")."""
    if result.download_url and (url := _nyaa_https(result.download_url)):
        return url
    match = _VIEW_URL_RE.match(result.url.strip())
    if match:
        return _nyaa_https(f"{match.group(1)}/download/{match.group(2)}.torrent")
    return None


def info_hash(magnet: str) -> str:
    """The magnet's v1 info hash as hex ("" if it isn't a valid magnet)."""
    try:
        return str(lt.parse_magnet_uri(magnet).info_hashes.v1)
    except RuntimeError:
        return ""


def fetch_torrent(url: str, magnet: str, cache_dir: Path) -> lt.torrent_info:
    """Download and parse a .torrent from Nyaa. When it is the magnet's torrent
    it is saved where StreamSession looks for metadata (and read from there
    next time). Raises OSError. Blocks: run it off the GUI thread."""
    expected = info_hash(magnet)
    meta = cache_dir / METADATA_DIR_NAME / f"{expected}.torrent"
    if expected and meta.is_file():
        try:
            return lt.torrent_info(str(meta))
        except RuntimeError:
            meta.unlink(missing_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "NyaaTorrent"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_TORRENT_BYTES + 1)
    if len(data) > MAX_TORRENT_BYTES:
        raise OSError("Nyaa didn't send a valid torrent file.")
    try:
        info = lt.torrent_info(lt.bdecode(data))
    except (RuntimeError, TypeError) as exc:
        raise OSError("Nyaa didn't send a valid torrent file.") from exc
    if expected and str(info.info_hashes().v1) == expected:
        try:
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_bytes(data)
        except OSError:
            pass  # only saves the metadata wait later
    return info


def list_episodes(result: SearchResult, cache_dir: Path) -> list[VideoFile]:
    """The result's video files: the same list (and paths) the player gets.

    Raises OSError if Nyaa can't be reached or sends something that isn't a
    torrent. Blocks: run it off the GUI thread.
    """
    url = torrent_url(result)
    if not url:
        raise OSError("This torrent has no Nyaa page to get its episodes from.")
    return video_files_of(fetch_torrent(url, result.magnet, cache_dir))
