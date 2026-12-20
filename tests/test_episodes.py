"""Episode ordering (streaming.episodes.order_episodes, local.find_videos).

Guards: "10" sorted before "2" (text order), multi-season batches out of
order, specials/OVAs/NCOP mixed in with the episodes, samples listed as
episodes, and title words ("Extra Show") mistaken for extras.
"""

import unittest

import helpers  # noqa: F401  (isolates HOME/TEMP; must come first)

from nyaatorrent.streaming.engine import VideoFile
from nyaatorrent.streaming.episodes import info_hash, order_episodes
from nyaatorrent.streaming.local import LocalSource, find_videos


def order(names):
    videos = [VideoFile(i, n, 100) for i, n in enumerate(names)]
    return [v.path for v in order_episodes(videos)]


class EpisodeOrder(unittest.TestCase):
    def test_numbers_by_value(self):
        names = [f"Show/[G] Show - {i}.mkv" for i in (10, 2, 1, 11, 3)]
        self.assertEqual(
            order(names), [f"Show/[G] Show - {i}.mkv" for i in (1, 2, 3, 10, 11)]
        )

    def test_multi_season(self):
        names = [
            "Show/Season 10/Show S10E01.mkv",
            "Show/Season 2/Show S02E10.mkv",
            "Show/Season 2/Show S02E02.mp4",
            "Show/Season 1/Show S01E01.mkv",
        ]
        self.assertEqual(
            order(names),
            [
                "Show/Season 1/Show S01E01.mkv",
                "Show/Season 2/Show S02E02.mp4",
                "Show/Season 2/Show S02E10.mkv",
                "Show/Season 10/Show S10E01.mkv",
            ],
        )

    def test_specials_and_extras_last_samples_out(self):
        d = "Show + OVA + Extras/"
        names = [
            d + "Extras/NCOP1.mkv",
            d + "[G] Show - 02.mkv",
            d + "Specials/[G] Show - SP1.mkv",
            d + "[G] Show - OVA.mkv",
            d + "[G] Show - 01.mkv",
            d + "[G] Show - NCED.mkv",
            d + "Sample/[G] Show - 01 sample.mkv",
            d + "[G] Show - 01-sample.mp4",
        ]
        self.assertEqual(
            order(names),
            [
                d + "[G] Show - 01.mkv",
                d + "[G] Show - 02.mkv",
                d + "[G] Show - OVA.mkv",
                d + "Specials/[G] Show - SP1.mkv",
                d + "[G] Show - NCED.mkv",
                d + "Extras/NCOP1.mkv",
            ],
        )

    def test_only_samples_are_kept(self):
        self.assertEqual(order(["sample.mkv"]), ["sample.mkv"])

    def test_single_file_and_title_words(self):
        names = ["Extra Show - 02.mkv", "Extra Show - 01.mkv"]
        self.assertEqual(order(names), ["Extra Show - 01.mkv", "Extra Show - 02.mkv"])
        self.assertEqual(order(["Movie.mp4"]), ["Movie.mp4"])

    def test_episode_words_not_mistaken(self):
        names = ["Show/Show - 01 [1080p].mkv", "Show/Show - Episode 02 [1080p].mkv"]
        self.assertEqual(order(names), names)


class LocalFolder(unittest.TestCase):
    def test_find_videos_orders_and_filters(self):
        root = helpers.fresh_dir("episodes_local") / "Show"
        root.mkdir()
        for name in ("Show - 10.mkv", "Show - 2.mkv", "Show - 1.mp4", "notes.txt"):
            (root / name).write_bytes(b"x" * 10)
        paths = [v.path.replace("\\", "/") for v in find_videos(root)]
        self.assertEqual(
            paths, ["Show/Show - 1.mp4", "Show/Show - 2.mkv", "Show/Show - 10.mkv"]
        )
        src = LocalSource(root)
        src.select(src.video_files()[0])
        self.assertEqual(src.read(0, 4), b"xxxx")
        self.assertEqual(src.prebuffer_status(), (0, 0, True))
        src.close()
        self.assertTrue(src.closed)


class InfoHash(unittest.TestCase):
    def test_info_hash_from_magnet(self):
        key = "a" * 40
        self.assertEqual(info_hash(f"magnet:?xt=urn:btih:{key}&dn=x"), key)


if __name__ == "__main__":
    unittest.main()
