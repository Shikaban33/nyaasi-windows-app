package com.nyaatorrent

import android.app.Application
import android.os.Build
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import com.nyaatorrent.data.Http
import com.nyaatorrent.data.Library
import com.nyaatorrent.data.SettingsStore
import com.nyaatorrent.torrent.TorrentWarmer
import com.nyaatorrent.torrent.DownloadManager
import com.nyaatorrent.torrent.GoStreamEngine
import com.nyaatorrent.torrent.StreamCache
import com.nyaatorrent.torrent.StreamSession
import com.nyaatorrent.torrent.TorrentEngine
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.util.Date
import kotlin.concurrent.thread

/** Everything that lives as long as the app: the torrent engines, the stores. */
class AppContainer(app: Application) {
    val settings = SettingsStore(app)
    val library = Library(app)
    /** libtorrent: downloads, and watching a download while it downloads. */
    val engine = TorrentEngine(app)
    val downloads = DownloadManager(app, engine, settings)

    /** The torrent-engine library's saved state: .torrent files (`meta/`) and DHT nodes. */
    val streamStateDir = File(app.filesDir, "torrent-state")

    /** Streams (the player, warm-ups) through the torrent-engine library, into the stream cache folder. */
    val streams = GoStreamEngine(
        cacheDir = engine.streamDir,
        stateDir = streamStateDir,
        readAheadSeconds = { settings.current.readAheadSeconds },
    )

    /** Gets torrents ready while you look at them, so Watch starts at once. */
    val warmer = TorrentWarmer(
        streams,
        metaDir = File(engine.streamDir, StreamSession.METADATA_DIR),
        prebufferBytes = { settings.current.bufferMb * (1L shl 20) },
        readAheadSeconds = { settings.current.readAheadSeconds },
        enabled = { settings.current.prewarmTorrents },
        isDownload = { downloads.handleFor(it) != null },
    )

    /**
     * Trim the library's saved .torrent files: those of torrents still in the
     * stream cache stay; the rest within [maxBytes] (0: none of them). Blocking.
     */
    fun trimStreamMetadata(maxBytes: Long = StreamCache.METADATA_MAX_BYTES) {
        StreamCache.trimMetadata(
            File(streamStateDir, STREAM_META_DIR),
            maxBytes = maxBytes,
            keepKeys = StreamCache.cachedKeys(engine.streamDir),
        )
    }

    private companion object {
        /** The library keeps saved .torrent files in `stateDir/meta` (torrent-engine README). */
        const val STREAM_META_DIR = "meta"
    }
}

class NyaaApp : Application(), SingletonImageLoader.Factory {
    lateinit var container: AppContainer
        private set

    /** Coil (covers) loads through the app's one OkHttp client: shared connection pool, DNS cache, User-Agent. */
    override fun newImageLoader(context: PlatformContext): ImageLoader =
        ImageLoader.Builder(context)
            .components { add(OkHttpNetworkFetcherFactory(callFactory = { Http.client })) }
            .build()

    override fun onCreate() {
        super.onCreate()
        installCrashLog()
        container = AppContainer(this)
        thread(name = "torrent-start") {
            container.engine.ensureStarted()
            // Trim the stream cache to its limit at startup
            StreamCache.prune(
                container.engine.streamDir,
                container.settings.current.cacheGb * (1L shl 30),
            )
            container.trimStreamMetadata()
        }
    }

    /** The app left the screen (or memory is short): save the stream engine's DHT nodes for a warm next start. */
    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level >= android.content.ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN && ::container.isInitialized) {
            thread(name = "torrent-state-save", isDaemon = true) { container.streams.saveState() }
        }
    }

    /**
     * Last resort: an exception nobody caught, on any thread, writes its stack
     * trace to files/crash.txt (app-private storage, never sent anywhere) before
     * Android's own handler ends the app. Native crashes (SIGSEGV in libVLC or
     * libtorrent) skip this: those only show in logcat / the system tombstones.
     */
    private fun installCrashLog() {
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        val file = File(filesDir, CRASH_FILE)
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            runCatching {
                val trace = StringWriter().also { error.printStackTrace(PrintWriter(it)) }
                // Keep the last few crashes, not an ever-growing file
                if (file.length() > MAX_CRASH_LOG_BYTES) file.delete()
                file.appendText(
                    "=== ${Date()} · thread \"${thread.name}\" · Android ${Build.VERSION.SDK_INT} · ${Build.MODEL}\n$trace\n",
                )
            }
            if (previous != null) {
                previous.uncaughtException(thread, error)
            } else {
                android.os.Process.killProcess(android.os.Process.myPid())
                kotlin.system.exitProcess(10)
            }
        }
    }

    private companion object {
        const val CRASH_FILE = "crash.txt"
        const val MAX_CRASH_LOG_BYTES = 256 * 1024L
    }
}
