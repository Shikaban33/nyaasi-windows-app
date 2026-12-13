# 🚧 WORK IN PROGRESS 🚧

> This project is actively under development. Features, APIs, and the UI may change frequently.

# NyaaTorrent

A lightweight, cross-platform desktop client for browsing and downloading torrents from Nyaa.si. Built with **PySide6** and **libtorrent**.

<p align="center">
  <img src="docs/images/main_page.png" alt="Main Page" width="800">
</p>

## Features

- **Search Nyaa.si** — Browse torrents by category and subcategory with real-time search.
- **Watch While Downloading** — Press ▶ Watch on a result to stream it in the built-in player (fullscreen with F or a double-click). For batch torrents the first episode starts right away and an episode dropdown lets you switch. If [VLC](https://www.videolan.org/) or [mpv](https://mpv.io/) is installed, an "Open in VLC/mpv" button gives full styled-subtitle support.
- **Download Management** — Active downloads with progress bars and cancel support.
- **Existing Downloads** — Auto-detects files already in your download folder.
- **Multi-Select Actions** — Select multiple downloads with checkboxes to move or delete in bulk.
- **Search History** — Recent searches are saved locally and accessible via a dropdown.
- **Dark & Light Themes** — Toggle between dark and light mode at any time.
- **Concurrent Downloads** — Control how many torrents download simultaneously.
- **Single Executable** — Build a standalone `.exe` with `make build`.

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
make run          # or: uv run nyaatorrent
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
- `NyaaTorrent_V<version>.exe` — Versioned build (version comes from `pyproject.toml`)
- `NyaaTorrent.exe` — Stable filename for shortcuts

## Project Structure

```
nyaasi-windows-app/
├── nyaatorrent/                 # The application package
│   ├── __main__.py              # `python -m nyaatorrent`
│   ├── app.py                   # Entry point (creates the Qt app and window)
│   ├── assets/                  # App icon
│   ├── streaming/               # "Watch while downloading"
│   │   ├── engine.py            # Downloads the video in playback order
│   │   ├── server.py            # Local HTTP server that feeds the player
│   │   ├── player.py            # Built-in player page
│   │   └── external.py          # Finds/launches VLC or mpv
│   ├── backend/                 # Non-GUI logic
│   │   ├── categories.py        # Nyaa.si categories and subcategories
│   │   ├── models.py            # SearchResult data model
│   │   ├── search.py            # Nyaa.si search
│   │   └── torrent_service.py   # libtorrent session and downloads
│   └── gui/                     # PySide6 user interface
│       ├── main_window.py       # Main window: search and downloads pages
│       ├── widgets.py           # Result cards and download rows
│       ├── task_manager.py      # Background jobs on Qt thread pools
│       ├── settings.py          # Settings/search history files and defaults
│       ├── styles.py            # Colors and stylesheet
│       └── utils.py             # Formatting and parsing helpers
├── scripts/
│   └── build_exe.py             # PyInstaller build script
├── docs/images/                 # Screenshots for README
├── Makefile                     # Common development tasks
├── pyproject.toml               # Dependencies, metadata and tool config
└── README.md
```

## Configuration

Settings and search history are stored as JSON files in your home directory:

- `~/.nyaatorrent_settings.json` — Theme, download path, categories, etc.
- `~/.nyaatorrent_search_history.json` — Last 20 search queries.

Streamed videos are stored temporarily in your system temp folder (`%TEMP%\NyaaTorrent\streams`) and deleted when you press Stop or close the app.

## License

MIT License. See [LICENSE](LICENSE) for details.
