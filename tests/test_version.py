"""App version from git tags (nyaatorrent/version.py), shared by the exe and
the APKs (nyaaandroidtorrent/app/build.gradle.kts parses tags the same way).

Guards: the exe and the APKs had separate hand-edited versions (1.1.2 and
0.1.0) that drifted from the GitHub release tags; versionCode must keep
growing across releases and dev builds, or Android refuses the update.
"""

import unittest

import helpers  # noqa: F401  (isolates HOME/TEMP)

from nyaatorrent import version


class ParseDescribe(unittest.TestCase):
    def test_at_a_tag(self):
        self.assertEqual(version.parse_describe("v2.1.0-0-gc11d01b\n"), "2.1.0")

    def test_after_a_tag(self):
        self.assertEqual(version.parse_describe("v2.1.0-5-gabc1234"), "2.1.0-dev.5")

    def test_not_a_version_tag(self):
        self.assertIsNone(version.parse_describe("torrent-engine-v0.2.0-0-gabc"))
        self.assertIsNone(version.parse_describe(""))


class VersionCode(unittest.TestCase):
    def test_grows_through_releases_and_dev_builds(self):
        order = ["1.1.2", "2.0.0", "2.1.0", "2.1.0-dev.5", "2.1.1", "2.2.0", "3.0.0"]
        codes = [version.version_code(v) for v in order]
        self.assertEqual(codes, sorted(set(codes)))
        self.assertEqual(version.version_code("2.1.0"), 2010000)
        self.assertEqual(version.version_code("2.1.0-dev.5"), 2010005)

    def test_dev_count_stays_below_next_patch(self):
        self.assertLess(
            version.version_code("2.1.0-dev.500"), version.version_code("2.1.1")
        )


class Current(unittest.TestCase):
    def test_this_checkout_has_a_version(self):
        self.assertRegex(version.current(), r"^\d+\.\d+\.\d+(-dev\.\d+)?$")


if __name__ == "__main__":
    unittest.main()
