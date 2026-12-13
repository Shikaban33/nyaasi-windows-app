# NyaaTorrent for Android (phones, tablets and TVs)

The Android version of NyaaTorrent: search Nyaa, stream episodes while they
download, download whole torrents, favorites, watch history and anime details
from AniList. It's one app: phones get a bottom bar, and TVs and tablets get
a sidebar you can use with the remote.

Built with Kotlin 2.5, Jetpack Compose, Media3 (ExoPlayer) and libtorrent4j (the
same libtorrent engine as the desktop app), on Android Gradle Plugin 9.5 and
Gradle 9.6, targeting Android 17 (API 37). It runs on Android 8.0 and newer.

## Build the APK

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
| `app-arm64-v8a-release.apk` | almost every phone and TV from the last ~7 years |
| `app-armeabi-v7a-release.apk` | older or low-end devices and some cheap TV boxes |
| `app-universal-release.apk` | any device, but bigger |

Release builds are signed with the debug key so they install directly. They're
fine for your own devices, not for publishing.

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
- **Streamed episodes (stream cache):** the app's cache folder, trimmed to the
  size set in Settings. Android may also clear it when storage runs low.

## How streaming works

The same approach as the desktop app (`app/src/main/java/com/nyaatorrent/torrent`):

- Only the chosen video file is downloaded. The start of the file (or your
  resume point) and its end (the index) are fetched first, then playback starts.
- ExoPlayer reads straight from the torrent through `TorrentDataSource`. A read
  gives the needed pieces short deadlines and waits until they arrive, so
  seeking just moves the deadlines.
- The torrent's metadata is saved, so cached episodes replay with no peers online.

## Notes

- Downloads keep going in the background with a notification. Android 15 limits
  that to 6 hours a day. On mobile data they pause unless "Download on Wi-Fi
  only" is off.
- Subtitles: ASS styling is simplified to plain text. Pick audio and subtitle
  languages in Settings, or switch tracks in the player.
