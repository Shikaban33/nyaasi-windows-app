# NyaaTorrent

Find, stream and download anime torrents from Nyaa.si, on **Windows** and **Android** (phones, tablets and TVs). Press ▶ Watch and an episode starts playing after a few MB, while it downloads.

- **Windows**: PySide6, libVLC, and a Go torrent engine ([anacrolix/torrent](https://github.com/anacrolix/torrent)) for streaming; libtorrent for downloads.
- **Android**: Kotlin and Jetpack Compose, Media3 and libVLC, the same Go torrent engine for streaming; libtorrent4j for downloads. See [nyaaandroidtorrent/README.md](nyaaandroidtorrent/README.md).

## Download

Get the latest version from [Releases](https://github.com/Shikaban33/nyaasi-windows-app/releases/latest):

| File | For |
|---|---|
| [`NyaaTorrent.exe`](https://github.com/Shikaban33/nyaasi-windows-app/releases/latest/download/NyaaTorrent.exe) | Windows 10/11 (64-bit) |
| [`NyaaTorrent-arm64-v8a-release.apk`](https://github.com/Shikaban33/nyaasi-windows-app/releases/latest/download/NyaaTorrent-arm64-v8a-release.apk) | almost every Android phone and TV |
| `NyaaTorrent-armeabi-v7a-release.apk` | older 32-bit Android devices |
| `NyaaTorrent-universal-release.apk` | any Android device (bigger) |
| `NyaaTorrent-x86_64` / `x86-release.apk` | emulators and x86 devices |

The exe and the APKs of a release have the same version number. The APKs are signed with the NyaaTorrent release key. Copies from before v2.1.0 used a different key, so uninstall those once before installing.

<p align="center">
  <img src="docs/images/main_page.png" alt="NyaaTorrent home page" width="800">
</p>

## Features

### Discover
- **Home Page** — Side-scrolling rows of what's trending, airing this season and ongoing, with posters, next-episode countdowns and scores from [AniList](https://anilist.co). Click a show to search Nyaa for it.
- **Search Nyaa.si** — Filter by category and subcategory, choose how many results to show and how to sort them (Best, seeders, size...). "Best" puts 1080p and well-seeded releases first and flagged ones last.
- **Anime Details** — Expand a result to see the show's cover, score, genres and synopsis.
- **Search History** — Recent searches are saved locally and accessible via a dropdown.

### Watch
- **Watch While Downloading** — Press ▶ Watch on any result to stream it in the built-in player. The video downloads in playback order, so it starts after only a few MB. Torrents you're likely to watch are warmed up in the background, so playback starts faster.
- **Plays Nearly Everything** — The built-in player uses libVLC: HEVC/10-bit video, TrueHD/AC3/DTS audio and styled ASS subtitles.
- **Batch Torrents** — The first episode starts right away; an episode dropdown lets you switch.
- **Resume Where You Left Off** — The app remembers the last episode and position you watched for each torrent.
- **Audio & Subtitle Defaults** — Pick your preferred audio and subtitle language once (e.g. Japanese audio, English subtitles); full subtitles are preferred over "Signs & Songs" tracks. Subtitles use one clear style: white, bold, with a thick black outline.
- **External Players** — If [VLC](https://www.videolan.org/) or [mpv](https://mpv.io/) is installed, an "Open in VLC/mpv" button gives full styled-subtitle support.
- **Watch Downloaded Files** — Completed downloads can be played in the same player.

### Organize
- **Favorites** — Heart a torrent to keep it in the Favorites page, along with the episode you last watched.
- **Download Management** — Progress bars, cancel support and a limit on how many torrents download at once.
- **Existing Downloads** — Auto-detects files already in your download folder.
- **Multi-Select Actions** — Select multiple downloads with checkboxes to move or delete in bulk.

### Everything else
- **Dark & Light Themes** — Switch between Night and Dawn from the sidebar.
- **Single Executable** — One `.exe` (with VLC in a `vlc` folder next to it), built with `make build`.

## Screenshots

### Search
Every result can be streamed (▶ Watch), downloaded or added to favorites.
<p align="center">
  <img src="docs/images/search_page.png" alt="Search page" width="800">
</p>

### Favorites
Favorites remember the episode and position you last watched.
<p align="center">
  <img src="docs/images/favorites_page.png" alt="Favorites page" width="800">
</p>

### Downloads
<p align="center">
  <img src="docs/images/downloads_page.png" alt="Downloads page" width="800">
</p>

### Settings
Default audio and subtitle languages, plus streaming buffer and cache options.
<p align="center">
  <img src="docs/images/settings_page.png" alt="Settings page" width="800">
</p>

## Player Shortcuts

| Key | Action |
|-----|--------|
| `Space` | Play / pause |
| `F`, `F11` or double-click | Toggle fullscreen |
| `Esc` | Exit fullscreen |
| `←` / `→` | Seek 10 seconds |
| `Shift` + `←` / `→` | Seek 3 seconds |
| `Ctrl` + `←` / `→` | Seek 1 minute |
| `↑` / `↓` | Volume up / down |
| `M` | Mute |

## Requirements

- [uv](https://docs.astral.sh/uv/): installs Python 3.12+ and all dependencies for you. To install it, run this in PowerShell, then restart your terminal:
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
- `make` (optional). Windows doesn't include it; install it with `winget install ezwinports.make` or `choco install make`. Each `make` command below also shows the plain `uv` command, so you can skip `make`.

## Installation

```bash
git clone https://github.com/Shikaban33/nyaasi-windows-app.git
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
| `make build_apk` | Build the Android release APKs |
| `make version` | Show the version builds get (from git tags) |
| `make release` | Publish the GitHub release for the current tag (exe + APKs) |
| `make fix` | Format and lint all code with ruff |
| `make test` | Run the fast test suite (`make test_slow` adds the integration tests) |
| `make clean` | Remove build artifacts |

## Building the Executable

To create a single `.exe` file (including the icon and bundled resources):

```bash
uv run python scripts/fetch_vlc.py   # once: downloads libVLC into vendor/vlc
make build
```

The output will be in `dist/`:
- `NyaaTorrent_V<version>.exe` — Versioned build
- `NyaaTorrent.exe` — Always a copy of the latest build, for shortcuts
- `vlc/` — libVLC; keep it next to the exe

The app depends on `pyside6-essentials` and `pyside6-addons` rather than the `pyside6` meta package, and the build lets PyInstaller's PySide6 hooks pick the Qt modules it imports (Core, Gui, Widgets, Multimedia with its FFmpeg plugin). Qt WebEngine and the other unused modules stay out of the exe.

The streaming engine `torrentengine.exe` comes from the `torrent-engine` package of [project-packages](https://github.com/Shikaban33/project-packages): a Python dependency (the release wheel, pinned in `pyproject.toml`) that `make setup`/`make sync` installs, and that `make build` bundles into the exe. The Android app pins the same version in `nyaaandroidtorrent/gradle/libs.versions.toml`. `NYAATORRENT_ENGINE_EXE=<path>` runs another engine exe (e.g. an unreleased build); without the engine the app streams with libtorrent.

Search results get quality chips (1080p, HEVC, 10-bit...) and warnings for releases that look fake (far too small for an episode) or suspicious (an .exe, a password in the name) from the `release-picker` package of project-packages, a Python dependency pinned in `pyproject.toml`; the Android app pins the same version. Watch and Download ask first on a flagged release. The "Best" sort is the package's `rank_releases`, and episode numbers, extras folders and info hashes come from the package too.

## Versions and Releases

Both apps take their version from git tags `vX.Y.Z` through the `versioning` package of [project-packages](https://github.com/Shikaban33/project-packages) (a Python dependency, and its Gradle file `nyaaandroidtorrent/gradle/versioning.gradle.kts`), so there's no version number to edit:

- On a tagged commit the version is `X.Y.Z`.
- N commits later it is `X.Y.Z-dev.N` (a test build).
- Android's `versionCode` follows from it and always grows (`2.1.0` → 2010000).

To release:

```bash
git tag v2.2.0                                   # on the commit to release
make build                                       # dist/NyaaTorrent_V2.2.0.exe
make build_apk                                    # Android APKs, version 2.2.0
make release                                     # pushes the tag, creates the release, uploads the exe and APKs
```

`make release` (the package's `versioning publish`) refuses to run if the commit isn't tagged, has uncommitted changes, the exe or APKs were built with another version, or an APK isn't signed with the release key (see [nyaaandroidtorrent/README.md](nyaaandroidtorrent/README.md#release-signing)). The exe is uploaded as `NyaaTorrent.exe`, so the download link above always gives the newest one. Release notes are GitHub's list of changes since the previous release.

## Project Structure

```
nyaasi-windows-app/
├── nyaatorrent/                 # The application package
│   ├── __main__.py              # `python -m nyaatorrent`
│   ├── app.py                   # Entry point (creates the Qt app and window)
│   ├── assets/                  # App icon
│   ├── streaming/               # "Watch while downloading"
│   │   ├── go_engine.py         # Streams through the Go torrent engine sidecar
│   │   ├── engine.py            # libtorrent streaming (used when the Go engine is missing)
│   │   ├── warmup.py            # Gets torrents ready to play before Watch
│   │   ├── episodes.py          # Episode lists of batch torrents
│   │   ├── server.py            # Local HTTP server that feeds the player
│   │   ├── player.py            # Built-in player page
│   │   ├── vlc_backend.py       # VLC engine for the built-in player
│   │   ├── overlay.py           # On-screen messages and fullscreen control bar
│   │   ├── cache.py             # Keeps recently watched episodes on disk
│   │   ├── local.py             # Plays already-downloaded files
│   │   └── external.py          # Finds/launches VLC or mpv
│   ├── backend/                 # Non-GUI logic
│   │   ├── anime_info.py        # Show info and posters from AniList
│   │   ├── categories.py        # Nyaa.si categories and subcategories
│   │   ├── library.py           # Favorites and watch progress
│   │   ├── models.py            # SearchResult data model
│   │   ├── search.py            # Nyaa.si search
│   │   ├── storage.py           # Reads/writes the JSON files
│   │   └── torrent_service.py   # libtorrent session and downloads
│   └── gui/                     # PySide6 user interface
│       ├── main_window.py       # Main window, sidebar and pages
│       ├── home_page.py         # Trending / seasonal poster rows
│       ├── anime_details.py     # Expandable show details in result cards
│       ├── widgets.py           # Result cards and download rows
│       ├── episode_list.py      # Episode picker for batch torrents
│       ├── easter_egg.py        # A little secret
│       ├── task_manager.py      # Background jobs on Qt thread pools
│       ├── settings.py          # Settings/search history files and defaults
│       ├── smooth_scroll.py     # Smooth mouse-wheel scrolling
│       ├── styles.py            # Colors and stylesheet
│       └── utils.py             # Formatting and parsing helpers
├── scripts/
│   ├── build_exe.py             # PyInstaller build script
│   └── fetch_vlc.py             # Downloads libVLC into vendor/vlc
├── tests/                       # unittest suites
├── nyaaandroidtorrent/          # The Android app (Kotlin/Compose)
├── vendor/                      # libVLC, shipped next to the build
├── docs/images/                 # Screenshots for README
├── Makefile                     # Common development tasks
├── pyproject.toml               # Dependencies, metadata and tool config
└── README.md
```

## Configuration

Your data is stored as JSON files in your home directory:

- `~/.nyaatorrent_settings.json` — Theme, download path, categories, player and streaming options, etc.
- `~/.nyaatorrent_search_history.json` — Last 20 search queries.
- `~/.nyaatorrent_favorites.json` — Favorited torrents.
- `~/.nyaatorrent_watch_history.json` — Last watched episode and position for each torrent.

Streamed videos are stored in your system temp folder (`%TEMP%\NyaaTorrent\streams`). By default they're deleted when you press Stop or close the app; turn on **Keep watched episodes** in Settings to keep recent ones so rewatching starts instantly. The **Clear cache** button empties the folder. AniList posters are cached in `%TEMP%\NyaaTorrent\covers`.

## License

MIT License. See [LICENSE](LICENSE) for details.
