"""Download VLC's player library for the built-in VLC player into vendor/vlc.

Usage: `uv run python scripts/fetch_vlc.py` (once; `make build` then copies
vendor/vlc next to the exe as dist/vlc). Takes the official 64-bit VLC zip
from videolan.org, checks it against the published SHA-256, and keeps only
what libVLC needs: libvlc.dll, libvlccore.dll and plugins/.
"""

import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.0.24"
BASE = f"https://get.videolan.org/vlc/{VERSION}/win64/vlc-{VERSION}-win64.zip"
ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "vendor" / "vlc"
KEEP = ("libvlc.dll", "libvlccore.dll", "plugins/")


def download(url: str, dest: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "NyaaTorrent-build"})
    with urllib.request.urlopen(request, timeout=60) as response, dest.open("wb") as f:
        shutil.copyfileobj(response, f)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "vlc.zip"
        print(f"Downloading {BASE} ...")
        download(BASE, archive)
        checksum = Path(tmp) / "vlc.zip.sha256"
        download(BASE + ".sha256", checksum)
        expected = checksum.read_text().split()[0].lower()
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual != expected:
            sys.exit(f"Checksum mismatch: got {actual}, expected {expected}")
        print("Checksum OK")

        if TARGET.exists():
            shutil.rmtree(TARGET)
        TARGET.mkdir(parents=True)
        prefix = f"vlc-{VERSION}/"
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                name = member.filename.removeprefix(prefix)
                if member.is_dir() or not name.startswith(KEEP) or ".." in name:
                    continue
                out = TARGET / name
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
    print(f"VLC {VERSION} ready in {TARGET}")


if __name__ == "__main__":
    main()
