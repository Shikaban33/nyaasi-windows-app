"""Download the Go torrent engine that streams ("Watch") into
vendor/torrentengine/torrentengine.exe.

Usage: `make engine` (or `uv run python scripts/fetch_engine.py`). Takes the
torrentengine.exe attached to the torrent-engine-v<VERSION> release of
project-packages (the torrent-engine package, built there by its workflow).
`make build` then bundles it into NyaaTorrent.exe. Raise VERSION to move to a
newer engine; the Android app pins the same version in
nyaaandroidtorrent/gradle/libs.versions.toml (torrentEngine).
"""

import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "0.2.1"
URL = (
    "https://github.com/Shikaban33/project-packages/releases/download/"
    f"torrent-engine-v{VERSION}/torrentengine.exe"
)
ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "vendor" / "torrentengine" / "torrentengine.exe"
STAMP = TARGET.with_name("VERSION")  # which version is there now


def main() -> None:
    if TARGET.is_file() and STAMP.is_file() and STAMP.read_text().strip() == VERSION:
        print(f"torrentengine.exe {VERSION} is already in {TARGET.parent}")
        return
    print(f"Downloading {URL} ...")
    request = urllib.request.Request(URL, headers={"User-Agent": "NyaaTorrent-build"})
    with tempfile.TemporaryDirectory() as tmp:
        partial = Path(tmp) / "torrentengine.exe"
        with urllib.request.urlopen(request, timeout=120) as r, partial.open("wb") as f:
            shutil.copyfileobj(r, f)
        if partial.read_bytes()[:2] != b"MZ":  # not a Windows program
            sys.exit("The download isn't torrentengine.exe; nothing was changed.")
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(partial, TARGET)
    STAMP.write_text(VERSION + "\n")
    print(f"torrentengine.exe {VERSION} is in {TARGET.parent}")


if __name__ == "__main__":
    main()
