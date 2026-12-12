"""Build a single-file Windows executable with PyInstaller.

Usage: `make build` (or `uv run python scripts/build_exe.py`).
The result is written to dist/.
"""

import os
import shutil
from pathlib import Path

import PyInstaller.__main__

from nyaatorrent import __version__

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "nyaatorrent"
ASSETS = PACKAGE / "assets"
ICON = ASSETS / "icon.ico"
ICON_SOURCE = ASSETS / "anime_girl.png"  # used to regenerate icon.ico if missing
ICON_SIZES = [(s, s) for s in (256, 128, 96, 64, 48, 32, 24, 16)]

DIST = ROOT / "dist"
BUILD = ROOT / "build"


def ensure_icon() -> Path | None:
    """Return the app icon, creating it from ICON_SOURCE if needed."""
    if ICON.exists():
        return ICON
    if not ICON_SOURCE.exists():
        print("No icon found; building without one.")
        return None

    from PIL import Image

    img = Image.open(ICON_SOURCE)
    side = min(img.size)
    left = (img.width - side) // 2
    top = (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side))
    img = img.resize((256, 256), Image.Resampling.LANCZOS)
    img.save(ICON, format="ICO", sizes=ICON_SIZES)
    print(f"Created {ICON.name} from {ICON_SOURCE.name}")
    return ICON


def build() -> None:
    name = f"NyaaTorrent_V{__version__}"
    icon = ensure_icon()

    args = [
        str(PACKAGE / "__main__.py"),
        f"--name={name}",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        f"--paths={ROOT}",
        f"--distpath={DIST}",
        f"--workpath={BUILD}",
        f"--specpath={BUILD}",
        # Our own code and the runtime assets (icon)
        "--collect-submodules=nyaatorrent",
        f"--add-data={ASSETS}{os.pathsep}nyaatorrent/assets",
        # Third-party packages PyInstaller doesn't fully detect on its own
        "--hidden-import=libtorrent",
        "--hidden-import=lxml",
        "--hidden-import=urllib3",
        "--hidden-import=pydantic",
        "--collect-all=nyaapy",
        "--collect-all=requests",
        "--collect-binaries=PySide6",
        "--collect-data=PySide6",
        "--exclude-module=PySide6.scripts",
    ]
    if icon:
        args.append(f"--icon={icon}")

    print(f"Building {name}...")
    PyInstaller.__main__.run(args)

    exe = DIST / f"{name}.exe"
    if exe.exists():
        stable = DIST / "NyaaTorrent.exe"
        shutil.copy2(exe, stable)
        print(f"\nDone! Executable at: {exe}")
        print(f"Copied to stable name: {stable}")


if __name__ == "__main__":
    build()
