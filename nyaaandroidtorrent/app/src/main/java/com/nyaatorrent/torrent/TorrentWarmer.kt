package com.nyaatorrent.torrent

import android.util.Log
import com.nyaatorrent.data.SearchResult
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File

/**
 * Gets torrents ready to play before Watch is pressed.
 *
 * When a result's details or episodes are opened, its torrent is opened in
 * the streaming engine ([GoStreamEngine]) in the background: the file list
 * comes from Nyaa's .torrent, peers get connected and, once the file list is
 * known, the start and end of the episode you'd watch are preloaded below
 * everything a player wants ([StreamingSession.prefetch]). Watch then opens
 * its own session on the same torrent (the engine joins them, so the peers
 * and the data stay); the warm session is closed a little later
 * ([TAKE_GRACE_MS]), keeping its data.
 *
 * At most a few torrents are kept warm, each for a few minutes. Their data
 * stays in the stream cache folder and is trimmed with it (never while warm:
 * see [cacheEntries]).
 *
 * A torrent that is a download is never warmed: Watch plays the download.
 */
class TorrentWarmer(
    private val streams: GoStreamEngine,
    /** Where EpisodeList saves .torrent files (the stream cache's `.meta`), which the engine opens from. */
    private val metaDir: File,
    private val prebufferBytes: () -> Long,
    private val readAheadSeconds: () -> Int,
    private val enabled: () -> Boolean,
    /** Whether [key]'s torrent is a download (DownloadManager.handleFor). */
    private val isDownload: (String) -> Boolean,
) {
    private class Warm(val session: GoStreamSession, var touched: Long, val episodeHint: String?) {
        @Volatile var primed = false
        /**
         * The stream that took this torrent over closed with its data deleted
         * (stream cache off): this session closes the same way. The library
         * deletes only when the last session of a torrent closes, so whichever
         * of the two closes last does it.
         */
        @Volatile var deleteData = false
    }

    // An exception here (the engine, the network) must not take the app down:
    // uncaught, it would end the process from this background thread
    private val scope = CoroutineScope(
        SupervisorJob() + Dispatchers.IO + CoroutineExceptionHandler { _, e -> Log.w(TAG, "Warm-up failed", e) },
    )
    private val pool = HashMap<String, Warm>()
    private val pending = HashSet<String>()
    /** Pending warm-ups [discard] dropped (a download is being added): closed instead of pooled. */
    private val discarded = HashSet<String>()
    /** Torrents a stream has taken over (until [release]): never warmed again meanwhile. */
    private val streaming = HashSet<String>()
    /** Warm sessions a stream took over, until [TAKE_GRACE_MS] closes them: their data stays out of trimming. */
    private val taken = HashMap<String, Warm>()

    init {
        // Preload torrents whose file list just arrived; drop idle ones
        scope.launch {
            while (isActive) {
                delay(MAINTAIN_MS)
                runCatching { maintain() }.onFailure { Log.w(TAG, "Warm-up upkeep failed", it) }
            }
        }
    }

    /** Start getting [result] ready (no-op when off or already warm). */
    fun warm(result: SearchResult, episodeHint: String? = null) {
        if (!enabled() || result.magnet.isBlank()) return
        val key = result.key
        synchronized(this) {
            if (key in streaming) return
            pool[key]?.let {
                it.touched = now()
                return
            }
            if (!pending.add(key)) return
        }
        scope.launch {
            try {
                if (isDownload(key)) return@launch // Watch plays the download
                // The .torrent, saved where the engine looks for it: no metadata fetch from peers
                runCatching { EpisodeList.fetchTorrent(result, metaDir) }
                val session = streams.open(result.magnet, prebufferBytes(), readAheadSeconds())
                val warm = Warm(session, now(), episodeHint)
                // Again: a download may have started while the torrent opened. Before the
                // lock: it asks the download manager
                val download = isDownload(key)
                val evicted = synchronized(this@TorrentWarmer) {
                    val dropped = discarded.remove(key)
                    if (download || dropped || key in streaming || key in pool || !enabled()) {
                        null
                    } else {
                        pool[key] = warm
                        evictOverLimit()
                    }
                }
                if (evicted == null) {
                    // A stream took it over meanwhile (it opened its own session), a download
                    // of it started, or warming was turned off
                    closeKeepingData(session)
                    return@launch
                }
                evicted.forEach { closeKeepingData(it.session) }
                // Usually the file list isn't known yet: maintain() tries again
                prime(listOf(warm))
            } finally {
                synchronized(this@TorrentWarmer) {
                    pending.remove(key)
                    discarded.remove(key)
                }
            }
        }
    }

    /** Stop managing [key]'s torrent: a stream is taking it over (see [release]). */
    @Synchronized
    fun take(key: String) {
        pool.remove(key)?.let { warm ->
            // The stream opens its own session on this torrent: close the warm one
            // only after that, so the torrent (and its peers) never leaves the engine
            taken.remove(key)?.let { old -> scope.launch { closeTaken(old) } }
            taken[key] = warm
            scope.launch {
                delay(TAKE_GRACE_MS)
                synchronized(this@TorrentWarmer) {
                    if (taken[key] === warm) taken.remove(key)
                    Unit
                }
                closeTaken(warm)
            }
        }
        streaming += key
    }

    /**
     * The stream of [key] ended (or failed to start): it may be warmed again.
     * [deleteData]: the stream closes deleting its data (stream cache off); the
     * warm session it took over, if still open, then deletes it too when it
     * closes (see [Warm.deleteData]). No engine call: any thread.
     */
    @Synchronized
    fun release(key: String, deleteData: Boolean = false) {
        streaming -= key
        if (deleteData) taken[key]?.deleteData = true
    }

    /** Drop [key]'s warm torrent (a download of it is being added). Blocking: off the main thread. */
    fun discard(key: String) {
        val warm = synchronized(this) {
            // Still opening: close it when it's open instead of keeping it warm
            if (key in pending) discarded += key
            pool.remove(key)
        } ?: return
        closeKeepingData(warm.session)
    }

    /** Names in the stream folder used by warm torrents and the ones streams took over (keep them when trimming). */
    fun cacheEntries(): Set<String> {
        val sessions = synchronized(this) { (pool.values + taken.values).map { it.session } }
        return sessions.flatMap { s -> runCatching { s.cacheEntries() }.getOrDefault(emptySet()) }.toSet()
    }

    private fun maintain() {
        val closing = ArrayList<Warm>()
        val unprimed = synchronized(this) {
            val on = enabled()
            val old = pool.filterValues { !on || now() - it.touched > IDLE_MS || it.session.closed }
            old.keys.forEach { pool.remove(it) }
            closing += old.values
            pool.values.filter { !it.primed }
        }
        // Outside the lock: engine calls
        closing.forEach { closeKeepingData(it.session) }
        prime(unprimed)
    }

    /**
     * Preload the start and end of the episode you'd most likely watch, once
     * the engine knows the file list. Outside the lock (engine calls).
     */
    private fun prime(warms: List<Warm>) {
        for (warm in warms) {
            runCatching {
                if (warm.session.closed || !warm.session.hasMetadata()) return@runCatching
                val videos = warm.session.videoFiles()
                val video = videos.firstOrNull { it.path == warm.episodeHint } ?: videos.firstOrNull()
                if (video != null) warm.session.prefetch(video)
                warm.primed = true
            }.onFailure { Log.w(TAG, "Preloading a warm torrent failed", it) }
        }
    }

    private fun evictOverLimit(): List<Warm> {
        val evicted = ArrayList<Warm>()
        while (pool.size > MAX_WARM) {
            val oldest = pool.minByOrNull { it.value.touched }?.key ?: break
            pool.remove(oldest)?.let { evicted += it }
        }
        return evicted
    }

    /** Close a warm session a stream took over: as that stream asked (see [release]). */
    private fun closeTaken(warm: Warm) {
        runCatching { warm.session.close(deleteFiles = warm.deleteData) }
            .onFailure { Log.w(TAG, "Closing a warm torrent failed", it) }
    }

    /** Close a warm session; its data stays in the stream cache (trimmed with it). */
    private fun closeKeepingData(session: GoStreamSession) {
        runCatching { session.close(deleteFiles = false) }.onFailure { Log.w(TAG, "Closing a warm torrent failed", it) }
    }

    private fun now() = System.currentTimeMillis()

    private companion object {
        const val TAG = "TorrentWarmer"
        const val MAX_WARM = 3
        const val IDLE_MS = 5 * 60_000L
        const val MAINTAIN_MS = 2_000L
        /** How long a warm session stays open after a stream took its torrent over. */
        const val TAKE_GRACE_MS = 15_000L
    }
}
