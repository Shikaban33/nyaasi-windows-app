# Working rules for agents (NyaaTorrent)

Two apps live here:

- **Windows desktop app**: `nyaatorrent/`. It uses PySide6, libtorrent 2.0, and python-vlc with libvlc from `vendor/vlc`.
  - The user runs it with `make run` (an editable install, so changes apply on restart).
- **Android app**: `nyaaandroidtorrent/`. It uses Kotlin/Compose, Media3, libtorrent4j and libVLC.

## Tests: use and extend the written suites

Before writing a new test script, run the existing suites. Add new checks to them rather than writing throwaway scripts.

**Windows**: `tests/`, stdlib `unittest`. See `tests/README.md`.
- Fast suite: `make test`, or `uv run --no-sync python -m unittest discover -s tests -v`.
- `NYAATORRENT_SLOW=1`: local-seeder and playback tests.
- `NYAATORRENT_NETWORK=1`: real nyaa.si swarm tests. Keep requests to nyaa.si few.
- Fast suite takes about 35 s. The slow suite (`NYAATORRENT_SLOW=1 make test`, or `make test_slow`) takes about 6 min.
- Start every test module with `import helpers`, before any `nyaatorrent` import. That isolates HOME, USERPROFILE, TEMP and TMP and sets `NYAATORRENT_NO_AUDIO=1`.
- Shared helpers:
  - `helpers.seeder.LocalSeeder` and `make_offline()` for torrents.
  - `helpers.qt` (`qt_app`, `wait_for`, `offscreen`, `catch_errors`, `muted_players`) for the GUI.
  - `helpers.media.episode_folder()` for videos. `NYAATORRENT_TEST_VIDEO` overrides the test clip.
- Mark tests with `@helpers.slow` or `@helpers.network`, and put the guarded bug in the module docstring.
- To run one file: `uv run --no-sync python -m unittest discover -s tests -p "test_x.py"`.

**Android**: JVM unit tests in `nyaaandroidtorrent/app/src/test` (JUnit 4). See `nyaaandroidtorrent/TESTING.md`.
- Running them needs Gradle, which needs the user's approval.

When you fix a bug, add a test that guards it.

## Hard rules

**Builds**
- Don't build the Windows exe (no PyInstaller, no `make build`). The user builds it.
- Don't run Gradle, adb or an emulator for Android unless the user asks. Android edits must compile on the first try, so check APIs against the Gradle-cache jars and sources.

**Python environment**
- Use `uv run --no-sync` only. Never run `uv sync` or `uv add`, and don't touch `.venv`.
- `ruff check` and `ruff format --check` must pass.

**Isolation in tests**
- Point HOME, USERPROFILE, TEMP and TMP at a scratch folder. The stream cache lives in `%TEMP%`.
- Never read or write the user's real `~/.nyaatorrent_*.json`.

**Playback in tests**
- Playback must be silent.
- For VLC, set `NYAATORRENT_NO_AUDIO=1`, which plays into VLC's dummy audio output.
- Do NOT silence VLC with volume 0 or mute. VLC applies those to Windows' per-app audio session, which Windows remembers for `python.exe`, so the user's `make run` then starts with no sound (this happened).
- For the Qt engine, volume 0 on QAudioOutput is fine.
- Put test windows off-screen at (-4000,-4000).

**Git**
- No git commits unless the user asks.

## Invariants (past bugs; don't regress)

- **The `.parts` rule (libtorrent):** a file at priority 0 must never hold data in `.<infohash>.parts`.
  - Why: raising that file's priority later exports half-done pieces. That fails with `file_too_short` and pauses the torrent, which shows as "0 peers".
  - So files sharing a boundary piece get priority 1 (LOW on Android), with their other pieces at 0.
  - Cache pruning must keep the `.parts` files of live torrents.
- **`close_redundant_connections`** stays False.
- **VLC:**
  - Pass URLs `FullyEncoded`, because file names can contain spaces.
  - Never call python-vlc `media.tracks_get()`, which segfaults.
  - No Python `libvlc_log_set` callback, which deadlocks the GUI.
- **Subtitles:** one fixed style (white, bold, thick black outline, no box) in both apps, with no style settings.
- **Android:** use an owned `TorrentInfo` copy, never the raw `torrentFile()` pointer held across calls (use-after-free).
- **Qt widgets:** overlays, timers and signals must not touch deleted widgets.
