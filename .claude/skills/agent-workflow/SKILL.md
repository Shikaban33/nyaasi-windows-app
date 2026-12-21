---
name: agent-workflow
description: How work is split between worker agents and the tester agent in NyaaTorrent (Windows and Android apps, and the shared torrent-engine in ../project-packages). Read before spawning, briefing or acting as a worker or tester agent.
---

# NyaaTorrent agent workflow: workers build, then one tester tests

## The rule (owner's rule, 2026-12-20)

1. **Workers don't test.** A worker agent (builder or fixer) writes production
   code and may write or extend test files, but it **runs no tests**. That
   means no `make test`, no unittest runs, no slow or network tests, no
   `go test`, no Gradle, no adb and no emulator. A worker may run linters only:
   `uv run --no-sync ruff check` and `ruff format --check`, plus `gofmt` and
   `go vet` for Go. It ends with a report listing the files changed, any
   API/contract changes, the test files it wrote (not run), its assumptions and
   anything it is unsure of.
2. **Testing starts only after ALL workers of the round are finished.** While
   any worker is still writing code, nobody tests, and that includes the lead.
   Tests run on a moving tree give wrong results.
3. **Then the lead assigns the testing to a separate tester agent.** The
   tester gets the workers' reports, the files they own and the relevant spec
   or contract (e.g. `../project-packages/torrent-engine/go/cmd/torrentengine-server/PROTOCOL.md`).
   It doesn't get the lead's opinion of the code. One tester covers the whole
   round. Split it into a few testers only when the areas don't touch, e.g.
   Windows/Go and Android.
4. **The tester verifies; it doesn't fix.** It runs the existing suites first,
   adds only the missing checks as kept tests, and reports findings ranked by
   severity with evidence (a failing test, an error, file:line).
5. **Fixes go to a fixer agent** (a worker). Re-verifying is batched (rule 6).
6. **Testing is batched (owner's rule, 2026-12-21).** Not every fix gets a tester:
   - Let several fixes pile up. After each worker finishes, the **owner builds and
     tries the app** (Android Studio for Android, running the app for Windows).
     That is the check for small fixes.
   - Run **one light tester for the whole batch**: before a release or an engine
     tag, after risky changes (torrent engine, streaming, safety, deleting files),
     after big removals that break tests, every few rounds, or when the owner asks.
     Otherwise don't spawn one; tell the owner the change is ready to build.
7. **Workers delete tests for code they remove (owner's rule, 2026-12-21).** When
   a worker deletes production code, it also deletes the tests and fixtures that
   only tested that code, so the suite doesn't rot. It lists any other test it
   broke in its report for the next tester.
8. **Repeated runs** (flaky-test checks, benchmarks, stability loops):
   preferably **2 runs**, never more than **4** (owner's rule, 2026-12-21).
   E.g. `go test -count=2`, not 10.

## What the tester runs

- **Windows (Python):** `make test` (or `uv run --no-sync python -m unittest discover -s tests -v`),
  then `make test_slow` for the streaming, playback and engine areas the round
  touched. Use `NYAATORRENT_NETWORK=1` only when asked, and keep requests to
  nyaa.si few. Follow `tests/README.md` and `CLAUDE.md`, in particular: isolated
  HOME/TEMP, silent playback via `NYAATORRENT_NO_AUDIO=1` (never VLC volume 0
  or mute), and off-screen windows.
- **Torrent engine: only the Windows side tests it here** (owner's rule,
  2026-12-21). Windows uses the engine differently from Android: it runs the
  sidecar exe. Android uses the published Maven package, which project-packages
  tests.
  - Windows (the tester's job): run the Python suites against the real exe,
    `vendor/torrentengine/torrentengine.exe` from `make engine` (the released
    exe of the pinned version in `scripts/fetch_engine.py`).
  - Only when testing an unreleased engine change: `go vet` and
    `go test -tags "nowebtorrent nosqlite" ./cmd/...` in
    `../project-packages/torrent-engine/go` with the user-local toolchain
    (`env.sh`, `CGO_ENABLED=0`, `GOPROXY=off`), rebuild with
    `SKIP_GO_TESTS=1 bash build-desktop.sh`, copy `build/desktop/torrentengine.exe`
    to `vendor/torrentengine/`, and run `make engine` again afterwards to go
    back to the released one.
  - The engine core's own tests (`./torrentengine`) stay with project-packages.
  - Android: test only the app's own logic, not the engine package.
- **Android (`nyaaandroidtorrent/`):** JVM unit tests (`nyaaandroidtorrent/TESTING.md`).
  This needs Gradle, so only with the user's approval. Never `make build`, and
  never build the Windows exe.

## Packages live in project-packages (owner's rule, 2026-12-22)

- Reusable packages (`torrent-engine`, `release-picker`, any new one) live in
  the separate repo `c:\USER\Projects\project-packages`
  (`github.com/Shikaban33/project-packages`), never inside an app repo.
- To change a package or create a new one, work in that repo; then bump and
  release its version there (tag `<package>-v<version>`), and update the
  version the apps use.
- Apps consume packages as published artifacts, never copies of their code:
  - torrent-engine: Android from Maven on GitHub Packages
    (`gradle/libs.versions.toml`, `torrentEngine`); Windows the release's
    `torrentengine.exe` (`scripts/fetch_engine.py`, `VERSION`). Keep both pins
    on the same version.
  - versioning: Windows the release wheel (a dependency in `pyproject.toml`);
    Android its Gradle file, copied from the release into
    `nyaaandroidtorrent/gradle/versioning.gradle.kts` (the one file copied on
    purpose; replace it when updating the version).

## Limits

- Tests are kept and re-runnable: extend `tests/` and `nyaaandroidtorrent/app/src/test`,
  and never leave throwaway scripts behind.
- No git commits, tags or pushes unless the user asks.
