# Android unit tests

Plain JVM unit tests (JUnit 4) for the app's pure Kotlin logic. They need no
device, no emulator and no native libraries, and take seconds.

> **Note for agents:** add a test here instead of writing a throwaway check.
> Put it in `app/src/test/java/com/nyaatorrent/<package>/`, run the command
> below (only if the user allowed Gradle), and keep it. Never add Robolectric
> or instrumented (`androidTest`) tests: no device is available.

## Running

From `nyaaandroidtorrent/`:

```
./gradlew :app:testDebugUnitTest            # Windows: gradlew.bat :app:testDebugUnitTest
./gradlew :app:testDebugUnitTest --tests "com.nyaatorrent.torrent.LocalStreamServerTest"
./gradlew :app:testDebugUnitTest --tests "*StreamSessionPlanTest.noIgnoredFileEverSharesAWantedPiece"
```

The HTML report is in `app/build/reports/tests/testDebugUnitTest/index.html`.
`testReleaseUnitTest` also exists and runs the same tests; `assembleRelease`
doesn't compile or run them (JUnit is a `testImplementation` dependency only).

## What is covered

| Test (app/src/test/java/com/nyaatorrent/...) | Code under test |
| --- | --- |
| `torrent/LocalStreamServerTest` | `parseByteRange` (Range: `bytes=a-b`, `a-`, `-n`, past EOF/inverted/multi-range = 416), `responseHeader`, `statusHeader`, `streamMimeType` |
| `torrent/StreamSessionPlanTest` | `planPriorities`: the boundary-neighbour / ".parts" rule (a priority-0 file never shares a wanted piece), the preloaded episode and its neighbours, files wanted before staying LOW, pad/empty files, the probe piece; a 3000-layout randomized check |
| `torrent/TorrentLayout` (helper) | Test model of a v1 torrent's file <-> piece mapping (offsets, sizes, piece length) that feeds `planPriorities` |
| `torrent/EpisodeOrderTest` | `sortEpisodes` (episode numbers in number order, season folders, ties by path ignoring case), `VideoFile.name`, `EpisodeList.torrentUrl` |
| `torrent/ReleaseChecksTest` | ReleaseChecks.kt, the glue onto the release-picker package: `AnimeReleaseParser` / `parseRelease` (" - 05", "05v2", "[05]", "S2 - 05", underscores, "01-12"/"01 ~ 24" ranges, Batch, a year isn't an episode), `episodesInRelease`, `qualityChips`, `parseNyaaSize`, `safetyCheck` / `safetyBadges` / `safetyReasons` (FAKE / TOO_SMALL per anime episode, packs without a count UNKNOWN, red-flag names, the show's own title not a flag), `undecodableReason` / `decodeWarning` (fake `DeviceCaps`, VLC vs Android player wording), `releaseWarnings` ("anyway" remembered), `episodeNumberOf` (NCOP/NCED have none), `orderEpisodes` (samples hidden, creditless after the episodes, extras folders such as Bonus listed last, seasons, natural numbers) |
| `torrent/GoStreamEngineTest` | The adapter onto the torrent-engine library (GoStreamEngine.kt): `goVideoFiles` (videos only, no empty files, episode order, NCOP after the episodes), `goPrebufferBytes`, `goReadAheadBytes` (bitrate-based, floor and cap), `goEngineReadAheadBytes` (VLC's read-ahead), `goResumeRange` (resume point backs off half the prebuffer), `goBufferStatus` (ready when the start preload is here, no preload, or the file is cached), `GoStallWatch` (stall messages, reannounce rate, nothing wanted is not a stall), `goWantsData` (a read waiting long enough, the start preload pending, or the player buffering, VLC's only sign), `goAfterReaderClosed` (a read whose reader closed goes on only with the same file's new reader), `goDurationApplies` (a duration only sets its own file's read-ahead) |
| `torrent/ExpiringKeysTest` | `ExpiringKeys` (TorrentWarmer's hold on torrents a download is being added for: held until the time is up, re-adding extends it, expired keys dropped) |
| `torrent/StreamCacheTest` | `goCacheEntryKey` (the library's `<infohash>.go` folders), `metadataToDelete` (the library's saved .torrent files: age, size, keys of cached torrents kept) |
| `torrent/DownloadManagerLogicTest` | `decideSlot` (download limit, QUEUED, streamed downloads), `downloadStateOf`, downloads.json `encodeSavedDownloads` / `decodeSavedDownloads` |
| `data/ModelsTest` | `episodeLabel`, `isVideoName`, `torrentKey`, `buildMagnet`, `Categories`, `formatBytes`, `formatTime`, `WatchProgress.isFinished` |
| `data/SettingsTest` | `parseSettings` (defaults, maxDownloads 1..10, values no longer offered, track languages, search history), `writeSettings` round trip, `addToSearchHistory`, option lists |
| `data/AniListTest` | `guessTitle`, `searchTerm`, `formatWait`, `seasonOf`, `AniList.parseDetails` on `src/test/resources/anilist/media_details.json` |
| `data/NyaaClientTest` | `NyaaClient.toResult` (one RSS item's fields -> `SearchResult`) |
| `player/TrackPreferenceTest` | `trackMatchesLanguage`, `isPartialSubtitle` (the "Signs & Songs"/forced rule) |

Not covered (needs native code or Android): `DeviceDecoders` (MediaCodecList), libtorrent sessions, reading
pieces, the torrent-engine library's sessions and streams (`GoStreamSession`,
its native `libgojni.so`), the HTTP servers' sockets, ExoPlayer/VLC, Compose UI, SharedPreferences
themselves, `NyaaClient.parse` (android.util.Xml), AniList's synopsis cleanup
(android.text.Html).

## Adding tests

- **Only pure Kotlin can run here.** libtorrent4j, libVLC and the
  torrent-engine library can't load their native libraries on the JVM: don't
  create `TorrentInfo`, `TorrentHandle`, `Priority` arrays, a library
  `TorrentEngine`/`TorrentSession`, etc. Android framework calls (`Log`, `Uri.parse`,
  `Html`, `Xml`, `SharedPreferences`) throw "Method ... not mocked".
- **Logic buried in such a class:** move it into a small `internal` top-level
  function in the same file, taking plain values (numbers, strings, lambdas,
  or a generic type like `planPriorities<P>`), and have the class call it.
  Keep the change behaviour-preserving. `internal` is visible to tests.
  Existing examples: `parseByteRange` (LocalStreamServer.kt),
  `planPriorities` (StreamSession.kt), `decideSlot` (DownloadManager.kt),
  `parseSettings`/`writeSettings` via the `SettingsReader`/`SettingsWriter`
  interfaces (Settings.kt), `trackMatchesLanguage` (PlayerController.kt).
- **Samples** (JSON, text) go in `app/src/test/resources/<area>/` and are read
  with `javaClass.classLoader.getResourceAsStream(...)`. Make them small and
  synthetic; never fetch from the network in a test.
- **Locale:** `"%.2f".format(...)` uses the default locale (a comma in e.g.
  Lithuanian). Pin `Locale.US` in `@Before` as `ModelsTest` does.
- **Time zones / clocks:** pick values that give the same answer in every
  zone (see `NyaaClientTest`), and pass times in instead of reading the clock.
- Use JUnit 4 (`org.junit.Test`, `org.junit.Assert.*`). Coroutine tests would
  need `kotlinx-coroutines-test` (same version as `coroutines` in
  `gradle/libs.versions.toml`); it isn't added yet because nothing needs it.
- When a test pins down current behaviour that isn't a goal (e.g.
  `EpisodeOrderTest.unpaddedNumbersSortAsText`), say so in its comment.
