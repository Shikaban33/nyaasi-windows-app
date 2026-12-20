"""The test run never touches the user's real files.

Guards: tests (or agents' scripts) writing ~/.nyaatorrent_settings.json,
downloads, favorites, resume data or the stream cache of the real user.
helpers points HOME/USERPROFILE/TEMP/TMP at a temp folder before nyaatorrent
is imported; this checks every data path the app uses ended up there.
"""

import os
import tempfile
import unittest
from pathlib import Path

import helpers


class Isolation(unittest.TestCase):
    def test_env_points_at_test_root(self):
        for var in ("HOME", "USERPROFILE", "TEMP", "TMP"):
            self.assertIn(helpers.TEST_ROOT, Path(os.environ[var]).parents)
        self.assertEqual(Path.home(), helpers.HOME)
        self.assertEqual(Path(tempfile.gettempdir()), helpers.TEMP)

    def test_app_paths_isolated(self):
        helpers.check_isolated()


if __name__ == "__main__":
    unittest.main()
