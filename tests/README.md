# NyaaTorrent tests (Windows app)

Stdlib `unittest`, no extra packages. Run from the repo root:

```sh
make test                                                # fast suite (~10 s)
uv run --no-sync python -m unittest discover -s tests -v # same thing
NYAATORRENT_SLOW=1 make test                             # + integration (~6 min)
make test_slow                                           # same thing
uv run --no-sync python -m unittest discover -s tests -p "test_stream_engine.py" -k Stall
uv run --no-sync python tests/bench/bench_engine.py start seek   # timings only
```

Never `uv sync` / `uv add`; always `uv run --no-sync`.

## Env vars

| Var | Effect |
| --- | --- |
| `NYAATORRENT_SLOW=1` | Runs the integration tests: local seeder, downloads, playback, real MainWindow. |
| `NYAATORRENT_NETWORK=1` | Runs `test_network.py` (one nyaa.si search plus a real swarm). Keep requests to nyaa.si few. |
| `NYAATORRENT_TEST_VIDEO` | A short H.264/AAC video for playback tests. Default: the scratchpad's `sample/tutorial.mp4`. Playback tests skip if it's missing. Never commit a video. |
| `NYAATORRENT_KEEP_TEST_HOME=1` | Keeps the temp HOME/TEMP after the run, for debugging. Its path is printed at exit. |
| `NYAATORRENT_NO_AUDIO=1` | Always set by `helpers` for the whole run. VLC then plays into its dummy audio output (`--aout=adummy`). |
| `QT_QPA_PLATFORM=offscreen` | No native windows. The VLC playback tests then skip. |

## Layout

- `helpers/__init__.py`: the isolation (temp HOME, USERPROFILE, TEMP and TMP per run, plus `NYAATORRENT_NO_AUDIO=1`), `slow`/`network` skip decorators, `fresh_dir()` and `check_isolated()`.
- `helpers/seeder.py`: `LocalSeeder`, which seeds on 127.0.0.1 with DHT and LSD off, throttles with `set_upload_limit`, uses `x.pe` magnets, and builds multi-file batches with shared boundary pieces. Also `leech_session()`, `offline_service()` and `make_offline()`, which removes the public trackers. Plus `wait_until()`.
- `helpers/qt.py`: `qt_app()`, `pump()`, `wait_for()`, `offscreen()` (window at -4000,-4000), `catch_errors()`, `auto_answer_dialogs()` and `muted_players()` / `mute_qt()` / `assert_no_audio_env()`.
- `helpers/media.py`: `require_video()` and `episode_folder()`, which builds "Show - 01.mp4"... batches by hard-linking the test video.
- `helpers/torrents.py`: `make_torrent()`, which builds small .torrent files without seeding them.
- `helpers/fake_engine.py`: a fake Go engine sidecar (the torrent-engine PROTOCOL.md wire protocol, files served from `$FAKE_ENGINE_SOURCE`), run as a subprocess through `EngineProcess(command=[sys.executable, ...])`. `GET /<token>/log` lists the requests it got.
- `helpers/seeder.py` also has `LocalTracker`: an HTTP tracker on 127.0.0.1 pointing at a seeder. The Go engine honours `x.pe` too (guarded by `RealEngine.test_magnet_peers_without_a_tracker`); `tracker.magnet_for(seeder)` adds the tracker to the magnet. Start the real engine with `-bind 127.0.0.1`.
- Fast tests: `test_anime_info` (AniList lookups, matching, covers, and the disk cache of show details and Home rows; HTTP mocked), `test_titles` (release name → show, AniList hit picking, Home poster → nyaa search term; a table of real release names), `test_go_engine` (fake engine; its `RealEngine` class is slow and needs `vendor/torrentengine/torrentengine.exe`), `test_episodes`, `test_cache`, `test_warmer`, `test_server_http`, `test_vlc_backend`, `test_overlay`, `test_fullscreen` (fullscreen video edge to edge on black), `test_search_page` (Home page poster → search for its title), `test_preload_next` (next episode preloaded 5 min before the end), `test_release_checks` (quality chips, fake/suspicious warnings and the ask-before-Watch/Download, on the release-picker package), `test_version` (the app's version from the versioning package; the exe uses the baked-in one), `test_isolation`.
- Slow tests: `test_stream_engine`, `test_downloads`, `test_warmup_swarm`, `test_playback`. Network: `test_network`.
- `bench/bench_engine.py`: engine timings (start, seek, hole, prefetch, switch, close, cpu). It prints numbers and checks nothing.

## Adding tests (agents: read this)

1. **Extend these files.** Don't write a throwaway script in the scratchpad. If no module fits, add a `test_<area>.py`.
2. **Start each module with `import helpers`**, before any `nyaatorrent` import. It isolates HOME and TEMP. Importing it after nyaatorrent raises an error.
3. **Docstring first:** say what the module covers and which past bug it guards.
4. **Speed:** anything slower than a second or two, or anything that seeds, streams or plays, gets `@helpers.slow` (or a `setUpModule` skip). Anything that touches nyaa.si or a real swarm gets `@helpers.network`.
5. **Stay offline:** call `make_offline()` and use `LocalSeeder`. Data must never leave 127.0.0.1 unless the test is marked `network`.
6. **Playback is silent, always.** Wrap it in `muted_players()`.
   - **Qt engine:** set volume 0 and mute before play (`mute_qt()` does this for a bare `QAudioOutput`).
   - **VLC:** don't set anything on the player. `helpers` sets `NYAATORRENT_NO_AUDIO=1`, so VLC plays into its dummy audio output. Never call `set_volume()`, `audio_set_mute()` or the volume slider on VLC in tests. VLC applies those to Windows' per-app audio session, Windows remembers it for python.exe, and the user's real app lost its sound that way.
   - In both, the volume keys and the mute toggle are no-ops. Never raise the volume. Windows go off-screen through `offscreen()`.
7. **Real app bugs:** keep the failing test and mark it `@unittest.expectedFailure`, with a comment naming the bug. Don't weaken the assertion.
8. **Before you finish:** run `uv run --no-sync ruff check tests` and `uv run --no-sync ruff format --check tests`.
