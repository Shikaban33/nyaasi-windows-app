"""Build a single-file Windows executable with PyInstaller.

Usage: `make build` (or `uv run python scripts/build_exe.py`).
The result is written to dist/: NyaaTorrent_V<version>.exe, plus a copy named
NyaaTorrent.exe that is always the latest build. The version comes from git
tags (the versioning package): tag vX.Y.Z before building a release.
"""

import os
import shutil
from pathlib import Path

import PyInstaller.__main__
from versioning import current, write_version_file

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "nyaatorrent"
ASSETS = PACKAGE / "assets"
ICON = ASSETS / "icon.ico"
ICON_SOURCE = ASSETS / "anime_girl.png"  # used to regenerate icon.ico if missing
ICON_SIZES = [(s, s) for s in (256, 128, 96, 64, 48, 32, 24, 16)]

VLC_DIR = ROOT / "vendor" / "vlc"  # from scripts/fetch_vlc.py
DIST = ROOT / "dist"
BUILD = ROOT / "build"
# The version baked into the exe, which can't ask git (see nyaatorrent/__init__.py)
BUILD_VERSION = PACKAGE / "_build_version.py"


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
    version = current(ROOT)
    write_version_file(BUILD_VERSION, version)
    try:
        _build(version)
    finally:
        BUILD_VERSION.unlink(missing_ok=True)  # `make run` asks git again


def _build(version: str) -> None:
    name = f"NyaaTorrent_V{version}"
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
        "--hidden-import=vlc",
        # The streaming engine: the package, its torrentengine.exe (unpacked to
        # <_MEIPASS>/torrent_engine/bin/, where exe_path() looks) and its metadata
        "--collect-all=torrent_engine",
        # No --collect-all for PySide6: its hooks bundle just the imported Qt modules
        # and their plugins (QtMultimedia brings plugins/multimedia, incl. the
        # FFmpeg backend and its av*.dll), not every Qt DLL (WebEngine alone 200 MB)
        "--exclude-module=PySide6.scripts",
    ]
    if icon:
        args.append(f"--icon={icon}")
    check_engine()

    print(f"Building {name}...")
    PyInstaller.__main__.run(args)

    exe = DIST / f"{name}.exe"
    if exe.exists():
        stable = DIST / "NyaaTorrent.exe"
        shutil.copy2(exe, stable)
        print(f"\nDone! Executable at: {exe}")
        print(f"Copied to stable name: {stable}")
        copy_vlc()


def check_engine() -> None:
    """Stop the build if the torrent-engine package (with its exe) is missing:
    without it the exe would quietly stream with libtorrent."""
    try:
        import torrent_engine

        exe = torrent_engine.exe_path()
    except (ImportError, FileNotFoundError) as e:
        raise SystemExit(
            f"torrent-engine isn't installed ({e}); run `make sync`."
        ) from e
    print(f"Bundling torrent-engine {torrent_engine.__version__} ({exe})")


def copy_vlc() -> None:
    """Put VLC next to the exe (dist/vlc), where the built-in VLC player looks.
    Kept outside the exe: unpacking ~150 MB on every start would be slow."""
    if not (VLC_DIR / "libvlc.dll").is_file():
        print(
            "vendor/vlc not found: the exe uses an installed VLC, or Qt's player. "
            "Run `uv run python scripts/fetch_vlc.py` to ship VLC with it."
        )
        return
    target = DIST / "vlc"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(VLC_DIR, target)
    print(f"Copied VLC to {target} (ship it next to the exe)")


if __name__ == "__main__":
    build()
