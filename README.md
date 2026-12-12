# 🚧 WORK IN PROGRESS 🚧

> This project is actively under development. Features, APIs, and the UI may change frequently.

# NyaaTorrent

A lightweight, cross-platform desktop client for browsing and downloading torrents from Nyaa.si. Built with **PySide6** and **libtorrent**.

<p align="center">
  <img src="docs/images/main_page.png" alt="Main Page" width="800">
</p>

## Features

- **Search Nyaa.si** — Browse torrents by category and subcategory with real-time search.
- **Download Management** — Active downloads with progress bars, pause/resume, and cancel support.
- **Existing Downloads** — Auto-detects files already in your download folder.
- **Multi-Select Actions** — Select multiple downloads with checkboxes to move or delete in bulk.
- **Search History** — Recent searches are saved locally and accessible via a dropdown.
- **Dark & Light Themes** — Toggle between dark and light mode at any time.
- **System Tray Icon** — Runs in the background with a tray icon.
- **Concurrent Downloads** — Control how many torrents download simultaneously.
- **Single Executable** — Build a standalone `.exe` by running build_exe.py file.

## Screenshots

### Main Page
<p align="center">
  <img src="docs/images/main_page.png" alt="Main Page" width="800">
</p>

### Downloads Page
<p align="center">
  <img src="docs/images/downloads_page.png" alt="Downloads Page" width="800">
</p>

## Requirements

- [uv](https://docs.astral.sh/uv/): installs Python 3.12+ and all dependencies for you. To install it, run this in PowerShell, then restart your terminal:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
- `make` (optional). Windows doesn't include it; install it with `winget install ezwinports.make` or `choco install make`. Each `make` command below also shows the plain `uv` command, so you can skip `make`.

## Installation

```bash
git clone https://github.com/yourusername/nyaasi-windows-app.git
cd nyaasi-windows-app
make setup        # or: uv sync
```

You don't need to install Python yourself: if you don't have a suitable version, `uv` downloads one automatically.

## Running the App

```bash
make run          # or: uv run python -m project.gui.gui
```

## Development Commands

| Command | Description |
|---------|-------------|
| `make setup` | First-time setup (installs Python if needed + all dependencies) |
| `make run` | Launch the GUI |
| `make sync` | Update dependencies after pulling new changes |
| `make build` | Build the standalone executable with PyInstaller |
| `make fix` | Format and lint all code with ruff |
| `make clean` | Remove build artifacts |

## Building the Executable

To create a single `.exe` file (including the icon and bundled resources):

```bash
make build
```

The output will be in `dist/`:
- `NyaaTorrent_V1.1.1.exe` — Versioned build
- `NyaaTorrent.exe` — Stable filename for shortcuts

## Project Structure

```
nyaasi-windows-app/
├── project/
│   ├── gui/
│   │   ├── gui.py              # Main application window
│   │   ├── task_manager.py     # QThreadPool task scheduler
│   │   ├── styles.py           # Theme and stylesheet definitions
│   │   ├── types.py            # Constants and defaults
│   │   └── utils.py            # Settings and history helpers
│   ├── backend/
│   │   ├── nyaasi_handler.py   # Nyaa.si search API
│   │   ├── torrent_service.py  # libtorrent session manager
│   │   └── category_handler.py # Category/subcategory mappings
│   └── __init__.py
├── docs/images/                # Screenshots for README
├── build_exe.py                # PyInstaller build script
├── Makefile                    # Common development tasks
├── pyproject.toml              # Dependencies and metadata
└── README.md                   # This file
```

## Configuration

Settings and search history are stored as JSON files in your home directory:

- `~/.nyaatorrent_settings.json` — Theme, download path, categories, etc.
- `~/.nyaatorrent_search_history.json` — Last 20 search queries.

## License

MIT License. See [LICENSE](LICENSE) for details.
