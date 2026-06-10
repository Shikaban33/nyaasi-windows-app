"""Build script to create Windows executable using PyInstaller."""
import PyInstaller.__main__
import os
import sys
import urllib.request


def ensure_icon():
    """Download a free anime-style icon if none exists."""
    icon_path = "icon.ico"
    if os.path.exists(icon_path):
        return icon_path

    # Free anime torrent icon from IconArchive (CC license)
    icon_url = "https://icons.iconarchive.com/icons/icons8/windows-8/256/Anime-icon.png"

    print(f"Icon not found. Downloading anime icon...")
    try:
        # Try to download and convert to ICO
        import urllib.request
        temp_png = "temp_icon.png"
        urllib.request.urlretrieve(icon_url, temp_png)

        # Convert PNG to ICO using PIL if available
        try:
            from PIL import Image
            img = Image.open(temp_png)
            img.save(icon_path, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (32, 32), (16, 16)])
            os.remove(temp_png)
            print(f"✓ Created {icon_path}")
            return icon_path
        except ImportError:
            # If PIL not available, just use the PNG (PyInstaller supports it)
            os.rename(temp_png, icon_path.replace('.ico', '.png'))
            print("Note: Install Pillow for proper .ico conversion: uv add pillow")
            return icon_path.replace('.ico', '.png')
    except Exception as e:
        print(f"Could not download icon: {e}")
        return None


def build():
    """Build the executable."""
    # Ensure PyInstaller is installed
    try:
        import PyInstaller
    except ImportError:
        print("Installing PyInstaller...")
        os.system("uv add pyinstaller")

    # Get or create icon
    icon_path = ensure_icon()

    # Build arguments
    args = [
        "project/gui/gui.py",                # Entry point (gui submodule)
        "--name=NyaaTorrent",                # App name
        "--onefile",                         # Single exe file
        "--windowed",                        # No console window
        "--noconfirm",                       # Overwrite existing
        "--clean",                           # Clean build

        # Include project modules
        "--add-data=project/__init__.py;project",
        "--add-data=project/mappings.py;project",
        "--add-data=project/types.py;project",
        "--add-data=project/category_handler.py;project",
        "--add-data=project/nyaasi_handler.py;project",
        "--add-data=project/downloader.py;project",
        "--add-data=project/gui/__init__.py;project/gui",
        "--add-data=project/gui/gui.py;project/gui",

        # Hidden imports
        "--hidden-import=libtorrent",
        "--hidden-import=nyaapy",
        "--hidden-import=pydantic",
        "--hidden-import=customtkinter",
        "--hidden-import=darkdetect",
        "--hidden-import=requests",
        "--hidden-import=lxml",

        # Collect all customtkinter data
        "--collect-data=customtkinter",
        "--collect-data=darkdetect",
    ]

    # Add icon if available
    if icon_path and os.path.exists(icon_path):
        args.append(f"--icon={icon_path}")
        print(f"Using icon: {icon_path}")

    print("Building executable...")
    PyInstaller.__main__.run(args)
    print(f"\nDone! Executable at: dist/NyaaTorrent.exe")


if __name__ == "__main__":
    build()
