"""Episode ordering (streaming.episodes.order_episodes, local.find_videos).

Guards: "10" sorted before "2" (text order), multi-season batches out of
order, specials/OVAs/NCOP mixed in with the episodes, samples listed as
episodes, title words ("Extra Show") mistaken for extras, and two shows in
one folder ("Show - 01", "Show Kai - 01") interleaved by number. Episode
numbers and extras folders come from release-picker (file_episode with the
app's anime parser, is_extra_file): "[G] Show S2 - 05" is season 2 (whatever
the group name says), "Interviews"/"Featurettes" folders are extras, and an
episode titled "Free Sample" stays an episode (the package flags "sample"
anywhere in a file name). Base32 magnets give the same hex info hash.
"""

import unittest

import helpers  # noqa: F401  (isolates HOME/TEMP; must come first)

from nyaatorrent.streaming.engine import VideoFile
from nyaatorrent.streaming.episodes import info_hash, order_episodes
from nyaatorrent.streaming.local import LocalSource, find_videos


def order(names):
    videos = [VideoFile(i, n, 100) for i, n in enumerate(names)]
    return [v.path for v in order_episodes(videos)]


# (what it guards, names as listed in the torrent, expected watching order)
ORDER_CASES = [
    (
        "numbers by value, not text",
        [f"Show/[G] Show - {i}.mkv" for i in (10, 2, 1, 11, 3)],
        [f"Show/[G] Show - {i}.mkv" for i in (1, 2, 3, 10, 11)],
    ),
    (
        "multi-season by season folder and SxxEyy",
        [
            "Show/Season 10/Show S10E01.mkv",
            "Show/Season 2/Show S02E10.mkv",
            "Show/Season 2/Show S02E02.mp4",
            "Show/Season 1/Show S01E01.mkv",
        ],
        [
            "Show/Season 1/Show S01E01.mkv",
            "Show/Season 2/Show S02E02.mp4",
            "Show/Season 2/Show S02E10.mkv",
            "Show/Season 10/Show S10E01.mkv",
        ],
    ),
    (
        "anime S2 - 05 is season 2, whatever the group",
        [
            "Show/[A] Show S2 - 05.mkv",
            "Show/[A] Show S2 - 01.mkv",
            "Show/[B] Show S1 - 12.mkv",
            "Show/[B] Show S1 - 02v2.mkv",
        ],
        [
            "Show/[B] Show S1 - 02v2.mkv",
            "Show/[B] Show S1 - 12.mkv",
            "Show/[A] Show S2 - 01.mkv",
            "Show/[A] Show S2 - 05.mkv",
        ],
    ),
    (
        "an episode titled Free Sample stays an episode",
        ["Show/[G] Show - 02 - Free Sample.mkv", "Show/[G] Show - 01.mkv"],
        ["Show/[G] Show - 01.mkv", "Show/[G] Show - 02 - Free Sample.mkv"],
    ),
    (
        "Episode NN and - NN mixed",
        ["Show/Show - 01 [1080p].mkv", "Show/Show - Episode 02 [1080p].mkv"],
        ["Show/Show - 01 [1080p].mkv", "Show/Show - Episode 02 [1080p].mkv"],
    ),
    (
        "title word Extra isn't an extra",
        ["Extra Show - 02.mkv", "Extra Show - 01.mkv"],
        ["Extra Show - 01.mkv", "Extra Show - 02.mkv"],
    ),
    ("a single file", ["Movie.mp4"], ["Movie.mp4"]),
    ("only samples are kept", ["sample.mkv"], ["sample.mkv"]),
]


class EpisodeOrder(unittest.TestCase):
    def test_order_table(self):
        for what, names, expected in ORDER_CASES:
            with self.subTest(what):
                self.assertEqual(order(names), expected)

    # Regression (once episode numbers came from release-picker's
    # file_episode): two shows named differently in ONE folder were
    # interleaved by episode number (Show - 01, Show Kai - 01, Show - 02...).
    # The show part of the name now sorts before the episode number.
    def test_two_shows_in_one_folder_stay_apart(self):
        d = "Show + Show Kai/"
        names = [
            d + "[G] Show Kai - 02.mkv",
            d + "[G] Show - 02.mkv",
            d + "[G] Show 2 - 01.mkv",
            d + "[G] Show 2nd Season - 01.mkv",
            d + "[G] Show Kai - 01.mkv",
            d + "[G] Show - 01.mkv",
            d + "[G] Show 2nd Season - 02.mkv",
            d + "[G] Show 2 - 02 [1080p].mkv",
            d + "[G] Show - 3rd Season - 02.mkv",
            d + "[G] Show - 3rd Season - 01.mkv",
        ]
        result = order(names)
        shows = [name.rsplit(" - ", 1)[0] for name in result]
        # Each show's episodes together, 01 before 02 (which show is first is free)
        for i in range(0, len(shows), 2):
            self.assertEqual(shows[i], shows[i + 1], result)
            self.assertIn(" - 01", result[i], result)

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

    def test_package_extras_folders_after_episodes(self):
        names = [
            "Show/Bonus/OVA 01.mkv",
            "Show/Interviews/Cast Talk.mkv",
            "Show/Featurettes/Making Of.mkv",
            "Show/[G] Show - 02.mkv",
            "Show/[G] Show - 01.mkv",
        ]
        result = order(names)
        self.assertEqual(
            result[:2], ["Show/[G] Show - 01.mkv", "Show/[G] Show - 02.mkv"]
        )
        self.assertEqual(
            sorted(result[2:]),
            sorted(n for n in names if "[G]" not in n),
        )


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
    def test_hex_base32_and_no_magnet(self):
        b32 = "AERUKZ4JVPG66AJDIVTYTK6N54ASGRLH"
        for magnet, expected in (
            (f"magnet:?xt=urn:btih:{'a' * 40}&dn=x", "a" * 40),
            (f"magnet:?xt=urn:btih:{b32}", "0123456789abcdef0123456789abcdef01234567"),
            ("https://nyaa.si/view/1", ""),
        ):
            with self.subTest(magnet):
                self.assertEqual(info_hash(magnet), expected)


if __name__ == "__main__":
    unittest.main()
