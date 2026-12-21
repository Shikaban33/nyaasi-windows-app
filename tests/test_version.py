"""The app's version, from git tags through the versioning package
(project-packages; its own tests cover the tag rules and version codes).

Guards: the exe and the APKs had separate hand-edited versions (1.1.2 and
0.1.0) that drifted from the GitHub release tags; the exe, which can't run
git, must use the version scripts/build_exe.py bakes into it.
"""

import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (isolates HOME/TEMP)
from versioning import current

import nyaatorrent

ROOT = Path(nyaatorrent.__file__).resolve().parent.parent


class AppVersion(unittest.TestCase):
    def test_same_as_the_tags(self):
        self.assertEqual(nyaatorrent.__version__, current(ROOT))
        self.assertRegex(nyaatorrent.__version__, r"^\d+\.\d+\.\d+(-dev\.\d+)?$")

    def test_baked_version_wins(self):
        # What the exe sees: nyaatorrent/_build_version.py, never git
        import importlib
        import sys
        import types

        baked = types.ModuleType("nyaatorrent._build_version")
        baked.VERSION = "9.8.7"
        with mock.patch.dict(sys.modules, {"nyaatorrent._build_version": baked}):
            try:
                self.assertEqual(importlib.reload(nyaatorrent).__version__, "9.8.7")
            finally:
                sys.modules.pop("nyaatorrent._build_version", None)
                importlib.reload(nyaatorrent)
        self.assertNotEqual(nyaatorrent.__version__, "9.8.7")


if __name__ == "__main__":
    unittest.main()
