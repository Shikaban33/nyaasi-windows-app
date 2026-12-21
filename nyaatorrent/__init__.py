"""NyaaTorrent: search Nyaa.si and download torrents from a desktop app."""

from pathlib import Path

try:  # the exe can't run git: scripts/build_exe.py bakes the version in
    from nyaatorrent._build_version import VERSION as __version__
except ImportError:
    from versioning import current

    # From git tags vX.Y.Z (project-packages/versioning): "2.2.0" on a tagged
    # commit, "2.2.0-dev.N" after it, "0.0.0" without git
    __version__ = current(Path(__file__).resolve().parent.parent)
