package com.nyaatorrent

import android.app.Application
import android.os.Build
import com.nyaatorrent.data.Library
import com.nyaatorrent.data.SettingsStore
import com.nyaatorrent.torrent.TorrentWarmer
import com.nyaatorrent.torrent.DownloadManager
import com.nyaatorrent.torrent.StreamCache
import com.nyaatorrent.torrent.TorrentEngine
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.util.Date
import kotlin.concurrent.thread

/** Everything that lives as long as the app: one torrent session, the stores. */
class AppContainer(app: Application) {
    val settings = SettingsStore(app)
    val library = Library(app)
    val engine = TorrentEngine(app)
    val downloads = DownloadManager(app, engine, settings)
    /** Gets torrents ready while you look at them, so Watch starts at once. */
    val warmer = TorrentWarmer(
        engine,
        prebufferBytes = { settings.current.bufferMb * (1L shl 20) },
        enabled = { settings.current.prewarmTorrents },
    )
}

class NyaaApp : Application() {
    lateinit var container: AppContainer
        private set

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
