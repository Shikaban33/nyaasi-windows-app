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

Also guards:
- Every restart asked AniList again for each show and for the Home rows
  (memory-only caches), spending its small rate limit. Show details are now
  saved on disk (found: 7 days, not found: 1 day, errors never) and so are
  the Home rows (1 hour): a restart is served from disk with no request.
- AniList's first search hit was taken whatever it was: wrong covers. Now
  several hits come back in the same single request and the best one by
  name, season and format wins, or none.

No real requests: urllib's urlopen is replaced by a fake.
"""

import datetime
import email.message
import io
import json
import os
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


def one_piece() -> dict:
    return {
        "siteUrl": "https://anilist.co/anime/21",
        "idMal": 21,
        "title": {"romaji": "ONE PIECE", "english": "One Piece"},
        "coverImage": {"extraLarge": COVER, "large": THUMB},
        "description": "Pirates.",
        "genres": ["Action"],
        "format": "TV",
    }


def media(romaji: str, english: str = "", fmt: str = "TV", **extra) -> dict:
    """One AniList search hit."""
    slug = romaji.replace(" ", "-")
    return {
        "siteUrl": f"https://anilist.co/anime/{slug}",
        "title": {"romaji": romaji, "english": english or None},
        "coverImage": {"large": f"https://s4.anilist.co/cover/{slug}.jpg"},
        "format": fmt,
        **extra,
    }


def answer(*hits: dict, short: list | None = None) -> dict:
    """AniList's answer to the show search (and its shorter second search)."""
    data = {"full": {"media": list(hits)}}
    if short is not None:
        data["short"] = {"media": short}
    return {"data": data}


def media_answer() -> dict:
    return answer(one_piece())


def home_answer() -> dict:
    return {
        "data": {
            "trending": {
                "media": [
                    {
                        "title": {"romaji": "Sousou no Frieren", "english": "Frieren"},
                        "coverImage": {"large": THUMB},
                        "averageScore": 90,
                        "format": "TV",
                        "episodes": 28,
                        "nextAiringEpisode": {"episode": 7, "timeUntilAiring": 7200},
                    }
                ]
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
        self.queries: list[dict] = []  # AniList request bodies

    def urlopen(self, request, timeout=None):
        url = request.full_url
        with self.lock:
            if url == anime_info.ANILIST_URL:
                body = json.loads(request.data)
                self.queries.append(body)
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
        self.clock = [1000.0]  # the cooldowns' clock
        self.wall = [1_700_000_000.0]  # the disk cache's clock
        self.info_dir = self.dir / "anilist"
        for patcher in (
            mock.patch.object(anime_info, "IMAGE_CACHE_DIR", self.dir / "covers"),
            mock.patch.object(anime_info, "INFO_CACHE_DIR", self.info_dir),
            mock.patch.object(anime_info.urllib.request, "urlopen", self.http.urlopen),
            mock.patch.object(anime_info, "_now", lambda: self.clock[0]),
            mock.patch.object(anime_info, "_wall_now", lambda: self.wall[0]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        anime_info.clear_caches(disk=True)
        self.addCleanup(anime_info.clear_caches)

    def restart(self) -> None:
        """A new run of the app: memory is empty, the disk isn't."""
        anime_info.clear_caches()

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
        self.http.answer = answer()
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
        self.restart()
        self.assertEqual(fetch_image(COVER), IMAGE)
        self.assertEqual(self.http.images, [COVER])
        leftovers = [p for p in (self.dir / "covers").iterdir() if ".part" in p.name]
        self.assertEqual(leftovers, [])

    def test_not_https_is_refused_without_a_request(self):
        with self.assertRaises(ValueError):
            fetch_image("file:///C:/Windows/win.ini")
        self.assertEqual(self.http.images, [])


class Matching(AnimeInfoCase):
    """Several AniList hits in one request; the best one by name, season and
    format, or none."""

    APOTHECARY = (
        media("Kusuriya no Hitorigoto", "The Apothecary Diaries"),
        media("Kusuriya no Hitorigoto 2nd Season", "The Apothecary Diaries Season 2"),
        media("Kusuriya no Hitorigoto 3rd Season", "The Apothecary Diaries Season 3"),
        media("Kusuriya no Hitorigoto: Bouhi no Hihou", fmt="MOVIE"),
    )

    def test_season_from_the_release_name_picks_the_entry(self):
        self.http.answer = answer(*self.APOTHECARY)
        name = "[Erai-raws] Kusuriya no Hitorigoto 2nd Season - 05 [1080p][MultiSub]"
        info = fetch_anime_info(guess_title(name))
        self.assertEqual(info.title, "Kusuriya no Hitorigoto 2nd Season")
        # AniList was asked for the show, not for "... Season 2"
        self.assertEqual(self.http.anilist, ["Kusuriya no Hitorigoto"])
        self.assertEqual(
            fetch_anime_info("Kusuriya no Hitorigoto").title, "Kusuriya no Hitorigoto"
        )
        self.assertEqual(len(self.http.anilist), 2)  # another season, another key

    def test_several_hits_in_one_request(self):
        self.http.answer = answer(*self.APOTHECARY)
        fetch_anime_info("The Apothecary Diaries Season 3")
        self.assertEqual(len(self.http.queries), 1)
        body = self.http.queries[0]
        self.assertGreater(body["variables"]["perPage"], 1)
        self.assertIn("synonyms", body["query"])

    def test_short_search_rides_in_the_same_request(self):
        # A dotted release name drops the apostrophe: AniList finds nothing
        # for the full name, its first words find the show
        frieren = media(
            "Sousou no Frieren",
            "Frieren: Beyond Journey’s End",
            synonyms=["Frieren at the Funeral"],
        )
        self.http.answer = answer(short=[frieren])
        info = fetch_anime_info(
            guess_title("Frieren.Beyond.Journeys.End.S01E05.1080p.WEB.h264-GROUP.mkv")
        )
        self.assertEqual(info.title, "Sousou no Frieren")
        self.assertEqual(len(self.http.queries), 1)
        self.assertEqual(self.http.queries[0]["variables"]["short"], "Frieren Beyond")

    def test_a_weak_match_is_not_found(self):
        self.http.answer = answer(media("Hoshi no Koe", fmt="OVA"), one_piece())
        self.assertIsNone(fetch_anime_info("Hoshi no Kirby"))

    def test_movie_and_synonyms(self):
        self.http.answer = answer(
            media("Jujutsu Kaisen"),
            media(
                "Jujutsu Kaisen 0",
                synonyms=["Gekijouban Jujutsu Kaisen 0"],
                fmt="MOVIE",
            ),
        )
        name = "[Judas] Gekijouban Jujutsu Kaisen 0 [BD 1080p][HEVC x265 10bit]"
        self.assertEqual(fetch_anime_info(guess_title(name)).title, "Jujutsu Kaisen 0")


class DiskCache(AnimeInfoCase):
    def test_restart_is_served_from_disk(self):
        self.assertEqual(fetch_anime_info("One Piece").thumb_url, THUMB)
        self.restart()
        info = fetch_anime_info("one piece")
        self.assertEqual(info.thumb_url, THUMB)
        self.assertEqual(info.genres, ("Action",))
        self.assertEqual(len(self.http.anilist), 1)
        leftovers = [p for p in self.info_dir.iterdir() if ".part" in p.name]
        self.assertEqual(leftovers, [])

    def test_memory_hit_does_not_read_the_disk(self):
        fetch_anime_info("One Piece")
        with mock.patch.object(anime_info, "_read_info") as read:
            fetch_anime_info("One Piece")
        read.assert_not_called()

    def test_round_trip_keeps_every_field(self):
        full = one_piece() | {
            "title": {
                "romaji": "ONE PIECE",
                "english": "One Piece",
                "native": "ワンピース",
            },
            "episodes": None,
            "duration": 24,
            "status": "RELEASING",
            "season": "FALL",
            "seasonYear": 1999,
            "averageScore": 87,
            "studios": {"nodes": [{"name": "Toei Animation"}]},
            "nextAiringEpisode": {"episode": 1181, "timeUntilAiring": 90000},
        }
        self.http.answer = answer(full)
        before = fetch_anime_info("One Piece")
        self.restart()
        self.assertEqual(fetch_anime_info("One Piece"), before)

    def test_countdown_ages_and_expires_when_the_episode_airs(self):
        self.http.answer = answer(
            one_piece()
            | {"nextAiringEpisode": {"episode": 1181, "timeUntilAiring": 7200}}
        )
        fetch_anime_info("One Piece")
        self.restart()
        self.wall[0] += 3000
        self.assertEqual(fetch_anime_info("One Piece").next_episode_in, 4200)
        self.restart()
        self.wall[0] += 4300  # aired: ask again for the next one
        fetch_anime_info("One Piece")
        self.assertEqual(len(self.http.anilist), 2)

    def test_found_expires_after_a_week(self):
        fetch_anime_info("One Piece")
        self.restart()
        self.wall[0] += anime_info.INFO_TTL - 60
        fetch_anime_info("One Piece")
        self.assertEqual(len(self.http.anilist), 1)
        self.restart()
        self.wall[0] += 120
        fetch_anime_info("One Piece")
        self.assertEqual(len(self.http.anilist), 2)

    def test_not_found_expires_sooner(self):
        self.http.answer = answer()
        self.assertIsNone(fetch_anime_info("Nothing Like It"))
        self.restart()
        self.wall[0] += anime_info.NOT_FOUND_TTL - 60
        self.assertIsNone(fetch_anime_info("Nothing Like It"))
        self.assertEqual(len(self.http.anilist), 1)
        self.restart()
        self.wall[0] += 120
        self.assertIsNone(fetch_anime_info("Nothing Like It"))
        self.assertEqual(len(self.http.anilist), 2)
        self.assertLess(anime_info.NOT_FOUND_TTL, anime_info.INFO_TTL)

    def test_errors_are_never_saved(self):
        self.http.answer = urllib.error.URLError("no network")
        with self.assertRaises(OSError):
            fetch_anime_info("One Piece")
        self.assertFalse(self.info_dir.exists() and any(self.info_dir.iterdir()))
        self.http.answer = http_error(429, retry_after="60")  # no retry sleep
        self.clock[0] += anime_info.ERROR_TTL + 1
        with self.assertRaises(RateLimitedError):
            fetch_anime_info("One Piece")
        self.assertFalse(self.info_dir.exists() and any(self.info_dir.iterdir()))

    def test_user_retry_still_asks_after_an_error(self):
        self.http.answer = urllib.error.URLError("no network")
        with self.assertRaises(OSError):
            fetch_anime_info("One Piece")
        self.http.answer = media_answer()
        self.assertIsNotNone(fetch_anime_info("One Piece", retry_errors=True))
        self.restart()
        self.assertIsNotNone(fetch_anime_info("One Piece", retry_errors=True))
        self.assertEqual(len(self.http.anilist), 2)

    def test_corrupt_or_old_files_are_misses(self):
        fetch_anime_info("One Piece")
        (path,) = self.info_dir.iterdir()
        for content in (
            b"{not json",
            b"",
            b"[]",
            json.dumps({"format": 0, "key": "one piece"}).encode(),
            json.dumps(
                {
                    "format": anime_info._DISK_FORMAT,
                    "key": "one piece",
                    "saved": self.wall[0],
                    "expires": self.wall[0] + 100,
                    "info": {"title": 5, "genres": "Action"},
                }
            ).encode(),
            json.dumps(
                {
                    "format": anime_info._DISK_FORMAT,
                    "key": "another show",
                    "saved": self.wall[0],
                    "expires": self.wall[0] + 100,
                    "info": None,
                }
            ).encode(),
        ):
            with self.subTest(content=content[:40]):
                path.write_bytes(content)
                self.restart()
                before = len(self.http.anilist)
                self.assertEqual(fetch_anime_info("One Piece").thumb_url, THUMB)
                self.assertEqual(len(self.http.anilist), before + 1)

    def test_concurrent_lookups_after_a_restart_read_the_disk_once(self):
        fetch_anime_info("One Piece")
        self.restart()
        reads = []
        real_read = anime_info._read_info

        def counting_read(key):
            reads.append(key)
            return real_read(key)

        with mock.patch.object(anime_info, "_read_info", counting_read):
            results = run_together(30, lambda _i: fetch_anime_info("One Piece"))
        self.assertTrue(all(r and r.thumb_url == THUMB for r in results))
        self.assertEqual(reads, ["one piece"])
        self.assertEqual(len(self.http.anilist), 1)

    def test_concurrent_first_lookups_make_one_request(self):
        self.hold_requests()
        results = run_together(30, lambda _i: fetch_anime_info("One Piece"))
        self.assertTrue(all(r and r.thumb_url == THUMB for r in results))
        self.assertEqual(len(self.http.anilist), 1)
        self.assertEqual(len(list(self.info_dir.iterdir())), 1)

    def test_old_shows_are_pruned(self):
        self.info_dir.mkdir(parents=True)
        for i in range(12):
            old = self.info_dir / f"old{i:02}.json"
            old.write_text("{}")
            os.utime(old, (1_000_000 + i, 1_000_000 + i))  # long ago
        with (
            mock.patch.object(anime_info, "MAX_INFO_FILES", 10),
            mock.patch.object(anime_info, "PRUNE_TO", 5),
            mock.patch.object(anime_info, "_writes_until_prune", 0),
        ):
            fetch_anime_info("One Piece")
        left = {p.name for p in self.info_dir.iterdir()}
        self.assertEqual(len(left), 5)
        self.assertIn(anime_info._info_path("one piece").name, left)  # the newest

    def test_clear_caches_disk_starts_clean(self):
        fetch_anime_info("One Piece")
        anime_info.clear_caches(disk=True)
        self.assertEqual(list(self.info_dir.iterdir()), [])
        fetch_anime_info("One Piece")
        self.assertEqual(len(self.http.anilist), 2)


class HomeCache(AnimeInfoCase):
    TODAY = datetime.date(2026, 12, 22)

    def test_restart_within_the_hour_is_served_from_disk(self):
        self.http.answer = home_answer()
        first = anime_info.fetch_home_sections(self.TODAY)
        self.assertEqual(first[0][1][0].title, "Sousou no Frieren")
        self.restart()
        self.wall[0] += 600
        again = anime_info.fetch_home_sections(self.TODAY)
        self.assertEqual(len(self.http.queries), 1)
        self.assertEqual(again[0][0], first[0][0])
        entry = again[0][1][0]
        self.assertEqual(entry.next_episode_in, 6600)  # aged by 10 minutes
        self.assertEqual(entry.english, "Frieren")

    def test_expires_after_an_hour_and_per_season(self):
        self.http.answer = home_answer()
        anime_info.fetch_home_sections(self.TODAY)
        self.wall[0] += anime_info.HOME_TTL + 1
        anime_info.fetch_home_sections(self.TODAY)
        self.assertEqual(len(self.http.queries), 2)
        anime_info.fetch_home_sections(datetime.date(2027, 1, 5))  # a new season
        self.assertEqual(len(self.http.queries), 3)

    def test_errors_and_empty_answers_are_not_saved(self):
        self.http.answer = urllib.error.URLError("no network")
        with self.assertRaises(OSError):
            anime_info.fetch_home_sections(self.TODAY)
        self.http.answer = {"data": {}}
        self.assertEqual(anime_info.fetch_home_sections(self.TODAY), [])
        self.http.answer = home_answer()
        self.assertTrue(anime_info.fetch_home_sections(self.TODAY))
        self.assertEqual(len(self.http.queries), 3)

    def test_corrupt_home_file_is_a_miss(self):
        self.http.answer = home_answer()
        anime_info.fetch_home_sections(self.TODAY)
        (self.info_dir / anime_info.HOME_FILE).write_text("{oops", encoding="utf-8")
        self.assertTrue(anime_info.fetch_home_sections(self.TODAY))
        self.assertEqual(len(self.http.queries), 2)


if __name__ == "__main__":
    unittest.main()
