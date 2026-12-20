"""AniList lookups and cover downloads (backend.anime_info), with HTTP mocked.

Guards the "50 requests for one show" bug: a search shows up to 50 result
cards, often episodes of the same show ("[SubsPlease] One Piece - 1180",
"- 1179", other groups and resolutions). Each card looks the show up and
downloads its cover. lru_cache didn't dedupe calls in flight, failures
(AniList's 429, network errors) weren't remembered, so every card asked
AniList again, which kept it refusing. Now: one AniList request per show
(titles compared by show_key), one download per image URL (and none on a
later run: disk cache), "not found" remembered, a failure shared by the
callers waiting for it and retried only later, and after a 429 nobody asks
AniList until the cooldown ends.

No real requests: urllib's urlopen is replaced by a fake.
"""

import email.message
import io
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import helpers

from nyaatorrent.backend import anime_info
from nyaatorrent.backend.anime_info import (
    RateLimitedError,
    fetch_anime_info,
    fetch_image,
    guess_title,
    show_key,
)

THUMB = "https://s4.anilist.co/file/anilistcdn/media/anime/cover/medium/one-piece.jpg"
COVER = "https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/one-piece.jpg"
IMAGE = b"\x89PNG fake cover bytes"

RELEASES = [
    "[SubsPlease] One Piece - 1180 (1080p) [ABCD1234].mkv",
    "[SubsPlease] One Piece - 1179 (1080p) [EF567890].mkv",
    "[SubsPlease] One Piece - 1180 (720p) [12345678].mkv",
    "[Erai-raws] One Piece - 1180 [1080p CR WEB-DL AVC AAC][MultiSub][1A2B3C4D]",
    "[Judas] ONE PIECE - 1178 [1080p][HEVC x265 10bit][Eng-Subs]",
    "One.Piece.E1180.1080p.WEB.h264",
]


def media_answer() -> dict:
    return {
        "data": {
            "Media": {
                "siteUrl": "https://anilist.co/anime/21",
                "idMal": 21,
                "title": {"romaji": "ONE PIECE", "english": "One Piece"},
                "coverImage": {"extraLarge": COVER, "large": THUMB},
                "description": "Pirates.",
                "genres": ["Action"],
            }
        }
    }


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        anime_info.ANILIST_URL, code, "error", headers, io.BytesIO(b"")
    )


class FakeHttp:
    """Replaces urlopen. Counts requests to AniList and image downloads, and
    holds each of them until `release` is set (so concurrent callers pile up
    while the first one is in flight)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.anilist: list[str] = []  # searched titles
        self.images: list[str] = []  # downloaded URLs
        self.release = threading.Event()
        self.release.set()
        self.answer: object = media_answer()  # dict, or an exception to raise

    def urlopen(self, request, timeout=None):
        url = request.full_url
        with self.lock:
            if url == anime_info.ANILIST_URL:
                body = json.loads(request.data)
                self.anilist.append(body["variables"].get("search", ""))
            else:
                self.images.append(url)
        self.release.wait(5)
        if url != anime_info.ANILIST_URL:
            return io.BytesIO(IMAGE)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return io.BytesIO(json.dumps(self.answer).encode())


def run_together(count: int, target) -> list:
    """Call target(i) from `count` threads at once: [result or exception]."""
    results: list = [None] * count
    start = threading.Barrier(count)

    def worker(i: int) -> None:
        start.wait(5)
        try:
            results[i] = target(i)
        except Exception as exc:  # noqa: BLE001 - collected for the test
            results[i] = exc

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive(), "a caller hung (deadlock?)"
    return results


class AnimeInfoCase(unittest.TestCase):
    def setUp(self):
        helpers.check_isolated()
        self.dir = Path(tempfile.mkdtemp(dir=helpers.TEMP))
        self.http = FakeHttp()
        self.clock = [1000.0]
        for patcher in (
            mock.patch.object(anime_info, "IMAGE_CACHE_DIR", self.dir / "covers"),
            mock.patch.object(anime_info.urllib.request, "urlopen", self.http.urlopen),
            mock.patch.object(anime_info, "_now", lambda: self.clock[0]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        anime_info.clear_caches()
        self.addCleanup(anime_info.clear_caches)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def hold_requests(self) -> None:
        """Keep the first request in flight for a moment, then let it finish."""
        self.http.release.clear()
        threading.Timer(0.3, self.http.release.set).start()


class SameShowKey(AnimeInfoCase):
    def test_episodes_groups_and_resolutions_are_one_show(self):
        keys = {show_key(guess_title(name)) for name in RELEASES}
        self.assertEqual(keys, {"one piece"})

    def test_key_ignores_case_punctuation_and_spaces(self):
        self.assertEqual(show_key("  Re:ZERO  kara"), show_key("re zero kara"))
        self.assertNotEqual(show_key("One Piece"), show_key("One Punch Man"))


class OneRequestPerShow(AnimeInfoCase):
    def test_concurrent_cards_of_one_show_make_one_request_and_one_download(self):
        self.hold_requests()

        def card(i: int) -> bytes:
            info = fetch_anime_info(guess_title(RELEASES[i % len(RELEASES)]))
            return fetch_image(info.thumb_url or info.cover_url)

        results = run_together(50, card)
        self.assertEqual(results, [IMAGE] * 50)
        self.assertEqual(len(self.http.anilist), 1, self.http.anilist)
        self.assertEqual(self.http.images, [THUMB])

        # Later cards (a new search) are answered from memory
        self.assertIsNotNone(fetch_anime_info("One Piece"))
        self.assertEqual(fetch_image(THUMB), IMAGE)
        self.assertEqual(len(self.http.anilist), 1)
        self.assertEqual(len(self.http.images), 1)

    def test_not_found_is_asked_once(self):
        self.http.answer = {"data": {"Media": None}}
        self.hold_requests()
        results = run_together(30, lambda _i: fetch_anime_info("Unknown Show"))
        self.assertEqual(results, [None] * 30)
        self.assertIsNone(fetch_anime_info("unknown show"))
        self.assertEqual(len(self.http.anilist), 1)

    def test_404_not_found_is_asked_once(self):
        self.http.answer = http_error(404)
        self.assertIsNone(fetch_anime_info("Nothing Like It"))
        self.assertIsNone(fetch_anime_info("Nothing Like It"))
        self.assertEqual(len(self.http.anilist), 1)

    def test_different_shows_are_asked_separately(self):
        fetch_anime_info("One Piece")
        fetch_anime_info("Sousou no Frieren")
        self.assertEqual(len(self.http.anilist), 2)


class Failures(AnimeInfoCase):
    def test_429_is_shared_then_cooled_down_then_retried(self):
        self.http.answer = http_error(429, retry_after="60")
        self.hold_requests()
        results = run_together(50, lambda _i: fetch_anime_info("One Piece"))
        self.assertTrue(all(isinstance(r, RateLimitedError) for r in results))
        self.assertEqual(len(self.http.anilist), 1)

        # During the cooldown nobody asks AniList, not even for another show
        self.clock[0] += 10
        with self.assertRaises(RateLimitedError):
            fetch_anime_info("One Piece")
        with self.assertRaises(RateLimitedError):
            fetch_anime_info("Sousou no Frieren")
        with self.assertRaises(RateLimitedError):
            fetch_anime_info("One Piece", retry_errors=True)
        self.assertEqual(len(self.http.anilist), 1)

        # Once it's over, the next lookup asks again and is remembered
        self.http.answer = media_answer()
        self.clock[0] += 60
        self.assertEqual(fetch_anime_info("One Piece").thumb_url, THUMB)
        self.assertEqual(fetch_anime_info("One Piece").thumb_url, THUMB)
        self.assertEqual(len(self.http.anilist), 2)

    def test_network_error_is_remembered_briefly(self):
        self.http.answer = urllib.error.URLError("no network")
        results = run_together(20, lambda _i: fetch_anime_info("One Piece"))
        self.assertTrue(all(isinstance(r, OSError) for r in results))
        self.assertEqual(len(self.http.anilist), 1)

        self.http.answer = media_answer()
        with self.assertRaises(OSError):
            fetch_anime_info("One Piece")  # still remembered
        self.assertEqual(len(self.http.anilist), 1)

        self.clock[0] += anime_info.ERROR_TTL + 1
        self.assertIsNotNone(fetch_anime_info("One Piece"))
        self.assertEqual(len(self.http.anilist), 2)

    def test_user_retry_skips_a_remembered_error(self):
        self.http.answer = urllib.error.URLError("no network")
        with self.assertRaises(OSError):
            fetch_anime_info("One Piece")
        self.http.answer = media_answer()
        self.assertIsNotNone(fetch_anime_info("One Piece", retry_errors=True))
        self.assertEqual(len(self.http.anilist), 2)


class ImageCache(AnimeInfoCase):
    def test_concurrent_downloads_of_one_image_download_once(self):
        self.hold_requests()
        results = run_together(20, lambda _i: fetch_image(COVER))
        self.assertEqual(results, [IMAGE] * 20)
        self.assertEqual(self.http.images, [COVER])

    def test_later_run_reads_the_disk_cache(self):
        self.assertEqual(fetch_image(COVER), IMAGE)
        anime_info.clear_caches()  # a new run: memory is empty, the disk isn't
        self.assertEqual(fetch_image(COVER), IMAGE)
        self.assertEqual(self.http.images, [COVER])
        leftovers = [p for p in (self.dir / "covers").iterdir() if ".part" in p.name]
        self.assertEqual(leftovers, [])

    def test_not_https_is_refused_without_a_request(self):
        with self.assertRaises(ValueError):
            fetch_image("file:///C:/Windows/win.ini")
        self.assertEqual(self.http.images, [])


if __name__ == "__main__":
    unittest.main()
