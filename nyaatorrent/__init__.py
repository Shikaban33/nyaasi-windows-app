"""NyaaTorrent: search Nyaa.si and download torrents from a desktop app."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("nyaatorrent")
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0.0.0"
