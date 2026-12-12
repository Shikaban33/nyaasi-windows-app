"""Build script to create Windows executable using PyInstaller."""

import os
import shutil
import sys
import urllib.request

import PyInstaller.__main__

VERSION = "V1.1.2"


def ensure_icon():
    """Find or create icon.ico from available image files."""
    icon_path = "icon.ico"
    if os.path.exists(icon_path):
        return icon_path

    image_extensions = [".png", ".jpg", ".jpeg", ".webp", ".bmp"]
    custom_images = [
        f
        for f in os.listdir(".")
        if any(f.lower().endswith(ext) for ext in image_extensions)
    ]

    if custom_images:
        img_file = custom_images[0]
        print(f"Found custom image: {img_file}")
        try:
            from PIL import Image

            img = Image.open(img_file)
            if img.width != img.height:
                size = min(img.width, img.height)
                left = (img.width - size) // 2
                top = (img.height - size) // 2
                img = img.crop((left, top, left + size, top + size))
            img = img.resize((256, 256), Image.Resampling.LANCZOS)
            img.save(
                icon_path,
                format="ICO",
                sizes=[
                    (256, 256),
                    (128, 128),
                    (96, 96),
                    (64, 64),
                    (48, 48),
                    (32, 32),
                    (24, 24),
                    (16, 16),
                ],
            )
            print(f"✓ Created {icon_path} from {img_file}")
            return icon_path
        except ImportError:
            print("Install Pillow: uv add pillow")
            return None
        except Exception as e:
            print(f"Could not convert image: {e}")

    print("No custom image found. Downloading default anime icon...")
    try:
        icon_url = (
            "https://icons.iconarchive.com/icons/icons8/windows-8/256/Anime-icon.png"
        )
        temp_png = "temp_icon.png"
        urllib.request.urlretrieve(icon_url, temp_png)
        from PIL import Image

        img = Image.open(temp_png)
        img.save(
            icon_path,
            format="ICO",
            sizes=[
                (256, 256),
                (128, 128),
                (96, 96),
                (64, 64),
                (48, 48),
                (32, 32),
                (24, 24),
                (16, 16),
            ],
        )
        os.remove(temp_png)
        print(f"✓ Created {icon_path}")
        return icon_path
    except Exception as e:
        print(f"Could not create icon: {e}")
        return None


def build():
    """Build the executable."""
    try:
        import PyInstaller
    except ImportError:
        print("Installing PyInstaller...")
        os.system("uv add pyinstaller")

    icon_path = ensure_icon()

    args = [
        "project/gui/gui.py",
        f"--name=NyaaTorrent_{VERSION}",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--add-data=project/__init__.py;project",
        "--add-data=project/backend/__init__.py;project/backend",
        "--add-data=project/backend/mappings.py;project/backend",
        "--add-data=project/backend/types.py;project/backend",
        "--add-data=project/backend/category_handler.py;project/backend",
        "--add-data=project/backend/nyaasi_handler.py;project/backend",
        "--add-data=project/backend/torrent_service.py;project/backend",
        "--add-data=project/gui/__init__.py;project/gui",
        "--add-data=project/gui/gui.py;project/gui",
        "--add-data=project/gui/task_manager.py;project/gui",
        "--hidden-import=project.gui.styles",
        "--hidden-import=project.gui.utils",
        "--hidden-import=project.gui.types",
        "--hidden-import=project.gui.task_manager",
        "--hidden-import=project.backend.types",
        "--hidden-import=project.backend.mappings",
        "--hidden-import=project.backend.category_handler",
        "--hidden-import=project.backend.nyaasi_handler",
        "--hidden-import=project.backend.torrent_service",
        "--hidden-import=libtorrent",
        "--hidden-import=nyaapy",
        "--hidden-import=nyaapy.nyaasi.nyaa",
        "--hidden-import=pydantic",
        "--hidden-import=PySide6",
        "--hidden-import=requests",
        "--hidden-import=lxml",
        "--hidden-import=urllib3",
        "--exclude-module=PySide6.scripts.deploy_lib",
        "--exclude-module=PySide6.scripts",
        "--collect-binaries=PySide6",
        "--collect-data=PySide6",
        "--collect-all=nyaapy",
        "--collect-all=requests",
    ]

    if icon_path and os.path.exists(icon_path):
        args.append(f"--icon={icon_path}")
        args.append(f"--add-data={icon_path};.")
        print(f"Using icon: {icon_path}")

    print("Building executable...")
    PyInstaller.__main__.run(args)

    src = os.path.join("dist", f"NyaaTorrent_{VERSION}.exe")
    dst = os.path.join("dist", "NyaaTorrent.exe")
    if os.path.exists(src):
        shutil.copy2(src, dst)
        print(f"\nDone! Executable at: {src}")
        print(f"Copied stable shortcut target to: {dst}")
    else:
        print(f"\nDone! Executable at: {src}")


if __name__ == "__main__":
    build()
