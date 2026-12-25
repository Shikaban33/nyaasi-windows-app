# NyaaTorrent for Android (phones, tablets and TVs)

The Android version of NyaaTorrent: search Nyaa, stream episodes while they
download, download whole torrents, favorites, watch history and anime details
from AniList. It's one app: phones get a bottom bar, and TVs and tablets get
a sidebar you can use with the remote.

Built with Kotlin 2.5, Jetpack Compose, Media3 (ExoPlayer), libVLC, the
`torrent-engine` streaming library (anacrolix/torrent, shared with Trixx), the
`release-picker` package (release names: quality, safety, episode files, device
decoders) and libtorrent4j (the same libtorrent engine as the desktop app, for
downloads), on
Android Gradle Plugin 9.5 and Gradle 9.9, targeting Android 17 (API 37). It
runs on Android 8.0 and newer.

## Build the APK

0. **One-time: a GitHub token.** The streaming library
   `io.github.shikaban33:torrent-engine` and `io.github.shikaban33:release-picker`
   come from GitHub Packages
   (`https://maven.pkg.github.com/Shikaban33/project-packages`), which needs a token even
   to download, and the account must be able to read `Shikaban33/project-packages`. Make a
   GitHub **personal access token (classic)** with the `read:packages` scope
   (GitHub → Settings → Developer settings → Personal access tokens) and put it
   in `~/.gradle/gradle.properties` (your user folder,
   `C:\Users\<you>\.gradle\gradle.properties` on Windows; **not** this project):

   ```properties
   gpr.user=Shikaban33
   gpr.key=ghp_xxxxxxxxxxxxxxxxxxxx
   ```

   Or set the environment variables `GITHUB_ACTOR` and `GITHUB_TOKEN`. Without
   it Gradle fails to resolve `torrent-engine` and `release-picker` (401).
1. Install [Android Studio](https://developer.android.com/studio). It brings the
   JDK and the Android SDK.
2. **File → Open** this `nyaaandroidtorrent` folder and let Gradle sync. The
   first sync downloads the libraries, which takes a few minutes.
3. **Build → Build App Bundle(s) / APK(s) → Build APK(s)**.

Or from a terminal (Android Studio's JDK must be on the PATH or in `JAVA_HOME`):

```
gradlew assembleRelease
```

The APKs land in `app/build/outputs/apk/release/`:

| File | For |
|---|---|
| `NyaaTorrent-arm64-v8a-release.apk` | almost every phone and TV from the last ~7 years |
| `NyaaTorrent-armeabi-v7a-release.apk` | older or low-end devices and some cheap TV boxes |
| `NyaaTorrent-x86_64-release.apk`, `NyaaTorrent-x86-release.apk` | emulators and x86 devices |
| `NyaaTorrent-universal-release.apk` | any device, but bigger |

The version comes from git tags `vX.Y.Z`, the same as the Windows exe (see the
main [README](../README.md#versions-and-releases)). Ready-made APKs are on the
[Releases](https://github.com/Shikaban33/nyaasi-windows-app/releases/latest) page.

### Release signing

Release APKs are signed with the NyaaTorrent release key, never the debug key.
The key stays outside the repo: a keystore file plus four lines in
`~/.gradle/gradle.properties` (your user folder, like the token above):

```properties
nyaatorrent.release.storeFile=C:/Users/<you>/.android/nyaatorrent-release.p12
nyaatorrent.release.storePassword=...
nyaatorrent.release.keyAlias=nyaatorrent
nyaatorrent.release.keyPassword=...
```

Without them `assembleRelease` still works, but the APKs come out unsigned
(`...-release-unsigned.apk`) and won't install. `make release` checks every
APK's key and refuses debug-signed or unsigned ones. Back up the keystore and
its password: Android only installs an update signed with the same key, so
losing it means every user has to uninstall to update.

Each per-CPU APK carries three native engines (libtorrent, libVLC and the
streaming library's `libgojni.so`, about 14-15 MB per CPU type); the universal
APK carries all four CPU types of each, so it is much bigger.

## Install

- **Phone:** copy the APK to the phone and open it. Allow "Install unknown apps"
  for your file manager when asked.
- **TV:** use an app like *Send Files to TV* or *Downloader*, or a USB stick,
  then open the APK. Or with adb: `adb connect <tv-ip>` then
  `adb install app-arm64-v8a-release.apk`.

NyaaTorrent shows up in the TV's app row too.

## Where things are stored

- **Downloads:** `Android/data/com.nyaatorrent/files/Downloads`. No storage
  permission is needed. Uninstalling the app deletes them.
- **Streamed episodes (stream cache):** the app's cache folder
  (`cache/streams`, one `<infohash>.go` folder per torrent), trimmed to the
  size set in Settings. Android may also clear it when storage runs low.
- **Streaming library state:** `files/torrent-state` (saved .torrent files
  and DHT nodes), trimmed at startup and by "Clear cache".

## How streaming works

Streams (`app/src/main/java/com/nyaatorrent/torrent`) go through the shared
`torrent-engine` library (`GoStreamEngine.kt` is the adapter onto it):

- Only video files are ever fetched, and only what the player reads or what is
  preloaded: the start of the episode (or your resume point) and its end (the
  index) first, then playback starts. Near the end of an episode the next one's
  start is preloaded.
- ExoPlayer reads straight from the torrent through `TorrentDataSource`; VLC
  (and "Open with") gets the library's `http://127.0.0.1` URL. Reads wait for
  the data, so seeking just moves where it downloads.
- Each torrent's data is one sparse file in the stream cache: no `.parts`
  files, no torrent file on disk under its own name.
- The torrent's metadata is saved, so cached episodes replay with no peers online.
- Watching a download while it downloads uses the download's own libtorrent
  torrent instead (`StreamSession`), so its files and priorities stay the
  download's.

## Release checks (the release-picker package)

`io.github.shikaban33:release-picker` (plain Kotlin/JVM, version in
`gradle/libs.versions.toml`) reads release names. The app's glue is
`torrent/ReleaseChecks.kt` (with an anime parser on top of the package's) and
`player/DeviceDecoders.kt`:

- **Quality chips** on each result: resolution, codec, 10-bit, HDR / Dolby
  Vision and audio format, only those the name names.
- **Safety:** a red-flag name (password, codec, .exe, keygen, crack) or a size
  far too small for an anime episode (about 24 min at the named resolution)
  gets a warning badge, and Watch / Download ask first, saying why. The size is
  judged only for a single episode or a numbered range ("01-12"); season packs
  and batches without a count aren't judged.
- **Batch episode lists:** episodes in number order ("2" before "10", season by
  season), samples left out, creditless openings and endings (NCOP/NCED) after
  the episodes, and files in extras folders (Extras, Bonus...: often OVAs and
  specials) last, so they stay playable. Only the list and its order change; which
  pieces download doesn't.
- **"Can this device play it?":** the hardware decoders are read once from
  `MediaCodecList`. Before Watch on a release they can't decode (e.g. 1080p
  10-bit HEVC on a phone without Main10), the app says so: with VLC it plays in
  software but may stutter or drain the battery; Android's player may not play
  it at all. "Watch anyway" is remembered for that release until the app closes.
- **Torrent keys:** a magnet's info hash is the package's `infoHashOf`
  (lower-case hex, base32 converted), the name libtorrent and the torrent-engine
  give the torrent.

Each result's name is parsed once (`ReleaseFacts`, worked out off the main thread
when the search results arrive) and shared by the card and the Watch / Download
warnings.

## Notes

- Downloads keep going in the background with a notification. Android 15 limits
  that to 6 hours a day. On mobile data they pause unless "Download on Wi-Fi
  only" is off.
- Subtitles: ASS styling is simplified to plain text. Pick audio and subtitle
  languages in Settings, or switch tracks in the player.
