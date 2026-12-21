"""Show titles (backend.titles): release name -> show, AniList hit picking,
and AniList title -> nyaa search. Pure string work, no network.

Guards:
- Result cards showed the wrong cover, or none: guess_title() left episode
  numbers in ("One Piece 1180 [1080p]"), cut titles that contain numbers,
  dropped the season (every season got season 1's cover), and AniList's
  first hit was taken whatever it was. Now the season is kept ("... Season
  2"), several hits are scored on all their names plus season and format,
  and a weak match is "not found" instead of another show's cover.
- Home page posters searched nyaa for AniList's full title ("2nd Season",
  subtitles after ":", symbols nyaa reads as operators such as "-word"), so
  groups that shorten the title or use the English one weren't found.
"""

# ruff: noqa: E501  (the fixture table holds real, long release names)

import unittest

import helpers  # noqa: F401  (isolates HOME/TEMP)

from nyaatorrent.backend.titles import (
    Candidate,
    best_match,
    guess_title,
    parse_release,
    search_term,
    short_search,
    show_key,
    split_title,
)

# (release name, expected guess_title)
RELEASES = [
    # SubsPlease
    ("[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2C3D4].mkv", "Sousou no Frieren"),
    ("[SubsPlease] One Piece - 1180 (1080p) [ABCD1234].mkv", "One Piece"),
    (
        "[SubsPlease] Kusuriya no Hitorigoto S2 - 13 (1080p) [ABCD1234].mkv",
        "Kusuriya no Hitorigoto Season 2",
    ),
    (
        "[SubsPlease] Dr. Stone - Science Future - 05 (1080p) [ABCD1234].mkv",
        "Dr. Stone - Science Future",
    ),
    ("[SubsPlease] Kaiju No. 8 - 05 (1080p) [12345678].mkv", "Kaiju No. 8"),
    (
        "[SubsPlease] Mob Psycho 100 III - 12 (1080p) [12345678].mkv",
        "Mob Psycho 100 Season 3",
    ),
    ("[SubsPlease] Oshi no Ko - 11 (1080p) [12345678].mkv", "Oshi no Ko"),
    ("[SubsPlease] Dandadan - 12 (1080p) [12345678].mkv", "Dandadan"),
    (
        "[SubsPlease] Re Zero kara Hajimeru Isekai Seikatsu - 51 (1080p) [1234ABCD].mkv",
        "Re Zero kara Hajimeru Isekai Seikatsu",
    ),
    ("[SubsPlease] Spy x Family - 37 (1080p) [12345678].mkv", "Spy x Family"),
    ("[SubsPlease] 86 - Eighty Six - 23 (1080p) [12345678].mkv", "86 - Eighty Six"),
    (
        "[SubsPlease] Zom 100 - Zombie ni Naru made ni Shitai 100 no Koto - 12v2 (720p)"
        " [12345678].mkv",
        "Zom 100 - Zombie ni Naru made ni Shitai 100 no Koto",
    ),
    (
        "[SubsPlease] Sousou no Frieren OVA - 01 (1080p) [AAAA1111].mkv",
        "Sousou no Frieren OVA",
    ),
    (
        "[SubsPlease] Boku no Hero Academia - 150 (1080p) [12345678].mkv",
        "Boku no Hero Academia",
    ),
    (
        "[SubsPlease] Shingeki no Kyojin - The Final Season Part 2 - 05 (1080p)",
        "Shingeki no Kyojin - The Final Season Part 2",
    ),
    # Erai-raws
    (
        "[Erai-raws] One Piece - 1180 [1080p CR WEB-DL AVC AAC][MultiSub][1A2B3C4D]",
        "One Piece",
    ),
    (
        "[Erai-raws] Kusuriya no Hitorigoto 3rd Season - 12 [1080p CR WEBRip HEVC AAC]"
        "[MultiSub][DC012696]",
        "Kusuriya no Hitorigoto Season 3",
    ),
    (
        "[Erai-raws] Dr. Stone - Science Future - 01 ~ 12 [1080p][Multiple Subtitle]",
        "Dr. Stone - Science Future",
    ),
    (
        "[Erai-raws] Ore dake Level Up na Ken Season 2 - Arise from the Shadow - 05"
        " [1080p CR WEB-DL AVC AAC][MultiSub][ABCDEF12]",
        "Ore dake Level Up na Ken Season 2",
    ),
    # ASW
    (
        "[ASW] Kusuriya no Hitorigoto - 60 [1080p HEVC x265 10Bit][AAC]",
        "Kusuriya no Hitorigoto",
    ),
    (
        "[ASW] Sousou no Frieren - 01-28 [1080p HEVC x265 10Bit][AAC]",
        "Sousou no Frieren",
    ),
    ("[ASW] Overlord IV - 13 [1080p HEVC][AAC]", "Overlord Season 4"),
    # Judas
    ("[Judas] ONE PIECE - 1178 [1080p][HEVC x265 10bit][Eng-Subs]", "ONE PIECE"),
    (
        "[Judas] Kusuriya no Hitorigoto (The Apothecary Diaries) - S03E12 [1080p]"
        "[HEVC x265 10bit][Multi-Subs] (Weekly)",
        "Kusuriya no Hitorigoto Season 3",
    ),
    (
        "[Judas] Jujutsu Kaisen (Season 2) [1080p][HEVC x265 10bit][Multi-Subs] (Batch)",
        "Jujutsu Kaisen Season 2",
    ),
    (
        "[Judas] Gekijouban Jujutsu Kaisen 0 [BD 1080p][HEVC x265 10bit][Multi-Subs]",
        "Gekijouban Jujutsu Kaisen 0",
    ),
    # EMBER
    (
        "[EMBER] Sousou no Frieren (2023) (Season 1) [BDRip] [1080p Dual Audio HEVC"
        " 10 bits DDP] (Frieren: Beyond Journey's End)",
        "Sousou no Frieren",
    ),
    (
        "[EMBER] Kimetsu no Yaiba S04E05 [1080p] [HEVC WEBRip]",
        "Kimetsu no Yaiba Season 4",
    ),
    (
        "[EMBER] Mushoku Tensei II - Isekai Ittara Honki Dasu (2023) (Season 2) [BDRip]"
        " [1080p Dual Audio HEVC 10 bits]",
        "Mushoku Tensei - Isekai Ittara Honki Dasu Season 2",
    ),
    # Yameii
    (
        "[Yameii] The Apothecary Diaries - S02E05 [English Dub] [CR WEB-DL 1080p]"
        " [ABCD1234]",
        "The Apothecary Diaries Season 2",
    ),
    (
        "[Yameii] Kaiju No. 8 - S01E05 [English Dub] [CR WEB-DL 1080p] [ABCD1234]",
        "Kaiju No. 8",
    ),
    # Tsundere-Raws
    (
        "[Tsundere-Raws] Kusuriya no Hitorigoto S2 - 05 VOSTFR (CR) [WEB 1080p x264 AAC]",
        "Kusuriya no Hitorigoto Season 2",
    ),
    (
        "[Tsundere-Raws] Shingeki no Kyojin Saison 4 - 28 VOSTFR (CR) [WEB 1080p x264 AAC]",
        "Shingeki no Kyojin Season 4",
    ),
    # VARYG
    (
        "Kusuriya no Hitorigoto S03E09 1080p CR WEB-DL MULTi AAC2.0 H 264-VARYG"
        " (The Apothecary Diaries, Multi-Subs)",
        "Kusuriya no Hitorigoto Season 3",
    ),
    (
        "The Apothecary Diaries S03E09 Problems Accumulate 1080p CR WEB-DL MULTi AAC2.0"
        " H.264-VARYG (Kusuriya no Hitorigoto, Multi-Subs)",
        "The Apothecary Diaries Season 3",
    ),
    ("Dr.Stone.S04E05.1080p.CR.WEB-DL.AAC2.0.H.264-VARYG", "Dr Stone Season 4"),
    # ToonsHub
    (
        "[ToonsHub] Spy x Family S03E05 1080p CR WEB-DL AAC2.0 H.264 (Multi-Subs)",
        "Spy x Family Season 3",
    ),
    (
        "[ToonsHub] Dan Da Dan S02E05 1080p NF WEB-DL AAC2.0 H.264 (Multi-Subs)",
        "Dan Da Dan Season 2",
    ),
    # Dotted WEB names
    (
        "Frieren.Beyond.Journeys.End.S01E05.1080p.WEB.h264-GROUP.mkv",
        "Frieren Beyond Journeys End",
    ),
    ("One.Piece.E1180.1080p.WEB.h264", "One Piece"),
    # Bare episode numbers vs titles with numbers
    ("One Piece 1180 [1080p]", "One Piece"),
    ("[Anime Time] One Piece 1180 [1080p]", "One Piece"),
    ("[Group] Darling in the FranXX 05 [1080p]", "Darling in the FranXX"),
    ("[Group] Show Name 012 [720p]", "Show Name"),
    ("Mob Psycho 100 [1080p]", "Mob Psycho 100"),
    ("[Group] Zom 100 [BD 1080p]", "Zom 100"),
    ("[Group] 86 [BD 1080p]", "86"),
    ("[Group] Kaiju No. 8 [BD 1080p]", "Kaiju No. 8"),
    ("[Group] Hunter x Hunter 2011 - 148 [1080p]", "Hunter x Hunter 2011"),
    ("[Group] Mobile Suit Gundam 0083 [BD]", "Mobile Suit Gundam 0083"),
    ("[Group] Mobile Suit Gundam 00 [BD]", "Mobile Suit Gundam 00"),
    ("[Group] Steins;Gate 0 - 05 [1080p]", "Steins;Gate 0"),
    ("[Group] Golgo 13 - 05 [480p]", "Golgo 13"),
    # Other shapes
    ("[Group] Chainsaw Man Movie - Reze-hen [1080p]", "Chainsaw Man Movie - Reze-hen"),
    ("[Group][Sousou no Frieren][05][1080p]", "Sousou no Frieren"),
    ("[Group] Bocchi the Rock! Vol.3 [BD 1080p]", "Bocchi the Rock!"),
    (
        "[Group] Bleach - Sennen Kessen-hen - 13 [1080p] | Bleach: Thousand-Year Blood War",
        "Bleach - Sennen Kessen-hen",
    ),
    (
        "[DKB] Kusuriya no Hitorigoto - S03E12 [1080p][END][HEVC x265 10bit][Multi-Subs]"
        "[weekly]",
        "Kusuriya no Hitorigoto Season 3",
    ),
]


class GuessTitle(unittest.TestCase):
    def test_release_names(self):
        self.assertGreaterEqual(len(RELEASES), 40)
        for name, expected in RELEASES:
            with self.subTest(name=name):
                self.assertEqual(guess_title(name), expected)

    def test_kind_is_kept_for_matching(self):
        self.assertEqual(parse_release(RELEASES[12][0]).kind, "OVA")
        self.assertEqual(
            parse_release("[Group] Chainsaw Man Movie - Reze-hen [1080p]").kind, "MOVIE"
        )
        self.assertIsNone(parse_release(RELEASES[0][0]).kind)

    def test_episodes_of_one_show_share_a_key(self):
        names = [n for n, title in RELEASES if show_key(title) == "one piece"]
        self.assertGreaterEqual(len(names), 5)
        seasons = {
            guess_title(n)
            for n, title in RELEASES
            # by its romaji name (one release leads with the English one)
            if title.startswith("Kusuriya") and ("S03" in n or "3rd" in n)
        }
        self.assertEqual(
            sum(title == "Kusuriya no Hitorigoto Season 3" for _, title in RELEASES), 4
        )
        self.assertEqual(seasons, {"Kusuriya no Hitorigoto Season 3"})


class SplitTitle(unittest.TestCase):
    def test_season_part_kind_and_year(self):
        cases = [
            ("Kusuriya no Hitorigoto 2nd Season", "Kusuriya no Hitorigoto", 2, None),
            ("Kusuriya no Hitorigoto Season 2", "Kusuriya no Hitorigoto", 2, None),
            ("Overlord IV", "Overlord", 4, None),
            ("Mushoku Tensei II: Isekai Ittara Honki Dasu", None, 2, None),
            ("Shingeki no Kyojin Season 3 Part 2", "Shingeki no Kyojin", 3, 2),
            ("Dr. STONE: SCIENCE FUTURE Part 2", "Dr. STONE: SCIENCE FUTURE", None, 2),
            ("Hunter x Hunter (2011)", "Hunter x Hunter", None, None),
            ("SPY×FAMILY Season 3", "SPY x FAMILY", 3, None),
        ]
        for title, base, season, part in cases:
            with self.subTest(title=title):
                split = split_title(title)
                if base is not None:
                    self.assertEqual(split.base, base)
                self.assertEqual(split.season, season)
                self.assertEqual(split.part, part)

    def test_macrons_and_fullwidth_fold(self):
        self.assertEqual(show_key("Ōoku"), show_key("Ooku"))
        self.assertEqual(show_key("ＳＰＹ×ＦＡＭＩＬＹ"), show_key("SPY x FAMILY"))
        self.assertEqual(show_key("  Re:ZERO  kara"), show_key("re zero kara"))

    def test_short_search(self):
        self.assertEqual(short_search("Frieren Beyond Journeys End"), "Frieren Beyond")
        self.assertEqual(short_search("Kusuriya no Hitorigoto"), "Kusuriya Hitorigoto")
        self.assertEqual(short_search("One Piece"), "")
        self.assertEqual(short_search("Oshi no Ko"), "Oshi Ko")


def hit(*names: str, fmt: str = "TV") -> Candidate:
    return Candidate(names=names, format=fmt)


APOTHECARY = [
    hit("Kusuriya no Hitorigoto", "The Apothecary Diaries", "薬屋のひとりごと"),
    hit(
        "Kusuriya no Hitorigoto 2nd Season",
        "The Apothecary Diaries Season 2",
        "Kusuriya no Hitorigoto Season 2",
    ),
    hit("Kusuriya no Hitorigoto 3rd Season", "The Apothecary Diaries Season 3"),
    hit("Maomao no Hitorigoto", fmt="ONA"),
    hit("Kusuriya no Hitorigoto: Bouhi no Hihou", fmt="MOVIE"),
]


class BestMatch(unittest.TestCase):
    def test_season_picks_the_entry(self):
        self.assertEqual(best_match("Kusuriya no Hitorigoto", APOTHECARY), 0)
        self.assertEqual(best_match("Kusuriya no Hitorigoto Season 2", APOTHECARY), 1)
        self.assertEqual(best_match("The Apothecary Diaries Season 3", APOTHECARY), 2)

    def test_roman_numeral_seasons(self):
        hits = [
            hit("Overlord"),
            hit("Overlord II"),
            hit("Overlord III"),
            hit("Overlord IV"),
        ]
        self.assertEqual(best_match("Overlord Season 4", hits), 3)
        self.assertEqual(best_match("Overlord", hits), 0)

    def test_format_picks_the_movie_or_ova(self):
        hits = [
            hit("Jujutsu Kaisen"),
            hit("Jujutsu Kaisen 0", "Gekijouban Jujutsu Kaisen 0", fmt="MOVIE"),
        ]
        self.assertEqual(best_match("Gekijouban Jujutsu Kaisen 0", hits), 1)
        self.assertEqual(best_match("Jujutsu Kaisen", hits), 0)
        frieren = [hit("Sousou no Frieren"), hit("Sousou no Frieren OVA", fmt="OVA")]
        self.assertEqual(best_match("Sousou no Frieren OVA", frieren), 1)

    def test_english_synonym_and_spacing(self):
        hits = [hit("Kaijuu 8-gou", "Kaiju No. 8")]
        self.assertEqual(best_match("Kaiju No. 8", hits), 0)
        self.assertEqual(best_match("Dan Da Dan", [hit("Dandadan", "DAN DA DAN")]), 0)
        self.assertEqual(best_match("Spy x Family", [hit("SPY×FAMILY")]), 0)
        self.assertEqual(
            best_match(
                "Frieren Beyond Journeys End",
                [
                    hit("Sousou no Frieren", "Frieren: Beyond Journey’s End"),
                ],
            ),
            0,
        )

    def test_shortened_light_novel_title(self):
        hits = [
            hit(
                "Tensei Kizoku no Isekai Boukenroku: Jichou wo Shiranai Kamigami no Shito"
            )
        ]
        self.assertEqual(best_match("Tensei Kizoku no Isekai Boukenroku", hits), 0)

    def test_a_weak_match_is_not_found(self):
        # AniList always returns something: a wrong cover is worse than none
        self.assertIsNone(
            best_match("Hoshi no Kirby", [hit("Hoshi no Koe", fmt="OVA")])
        )
        self.assertIsNone(
            best_match("Xyzzy Plugh Show", [hit("Plastic Memories"), hit("Plunderer")])
        )
        self.assertIsNone(best_match("One Piece", []))

    def test_anilist_order_breaks_ties(self):
        hits = [hit("Bleach"), hit("Bleach")]
        self.assertEqual(best_match("Bleach", hits), 0)


class SearchTerm(unittest.TestCase):
    def test_terms(self):
        cases = [
            (
                "Kusuriya no Hitorigoto 2nd Season",
                "The Apothecary Diaries Season 2",
                "(Kusuriya no Hitorigoto)|(The Apothecary Diaries)",
            ),
            ("Sousou no Frieren", "Frieren: Beyond Journey’s End", "Frieren"),
            ("【Oshi no Ko】", "Oshi No Ko", "Oshi no Ko"),
            ("SPY×FAMILY Season 3", "SPY x FAMILY Season 3", "SPY x FAMILY"),
            (
                "Ore dake Level Up na Ken: Season 2 -Arise from the Shadow-",
                "Solo Leveling Season 2 -Arise from the Shadow-",
                "(Ore dake Level Up na Ken)|(Solo Leveling)",
            ),
            ("Mushoku Tensei II: Isekai Ittara Honki Dasu", "", "Mushoku Tensei"),
            ("Overlord IV", "", "Overlord"),
            ("Hunter x Hunter (2011)", "Hunter x Hunter (2011)", "Hunter x Hunter"),
            ("Kimetsu no Yaiba: Yuukaku-hen", "Demon Slayer: Kimetsu no Yaiba", None),
            ("Ōoku: The Inner Chambers", "Ooku", "Ooku"),
            (
                "Chainsaw Man Movie: Reze-hen",
                "Chainsaw Man – The Movie: Reze Arc",
                None,
            ),
            ("86: Eighty Six", "86 EIGHTY-SIX", "86 Eighty Six"),
            ("Kanojo, Okarishimasu 4th Season", "Rent-a-Girlfriend Season 4", None),
            (
                "Tensei shitara Dainana Ouji Datta node, Kimama ni Majutsu wo Kiwamemasu",
                "",
                "Tensei shitara Dainana Ouji Datta node",
            ),
        ]
        for title, english, expected in cases:
            with self.subTest(title=title):
                term = search_term(title, english)
                if expected is not None:
                    self.assertEqual(term, expected)
                # Nothing nyaa reads as an operator, apart from our (a)|(b)
                inner = term.replace(")|(", " ").strip("()")
                self.assertNotRegex(inner, r"[-~:!?\"*+|()]")
                self.assertNotIn("Season", term)

    def test_specific_terms(self):
        self.assertEqual(
            search_term(
                "Kimetsu no Yaiba: Yuukaku-hen", "Demon Slayer: Kimetsu no Yaiba"
            ),
            "(Kimetsu no Yaiba)|(Demon Slayer)",
        )
        self.assertEqual(
            search_term(
                "Kanojo, Okarishimasu 4th Season", "Rent-a-Girlfriend Season 4"
            ),
            "(Kanojo Okarishimasu)|(Rent a Girlfriend)",
        )
        self.assertEqual(search_term("Chainsaw Man Movie: Reze-hen"), "Chainsaw Man")

    def test_without_english(self):
        self.assertEqual(search_term("Sousou no Frieren"), "Sousou no Frieren")
        self.assertEqual(search_term("Dr. STONE: SCIENCE FUTURE"), "Dr STONE")


if __name__ == "__main__":
    unittest.main()
