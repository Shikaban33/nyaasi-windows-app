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
    private class Warm(
        val key: String,
        val session: GoStreamSession,
        var touched: Long,
        val episodeHint: String?,
    ) {
        @Volatile var primed = false
        /**
         * The stream that took this torrent over closed with its data deleted
         * (stream cache off): this session closes the same way. The library
         * deletes only when the last session of a torrent closes, so whichever
         * of the two closes last does it. Set under the warmer's lock while the
         * session is in [taken] or [closingTaken] (see [closeTaken]).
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
    /** Taken-over sessions [closeTaken] is closing right now: a late [release] still reaches them. */
    private val closingTaken = HashSet<Warm>()
    /**
     * Torrents [discard] dropped because a download of them is being added:
     * not warmed again until the download manager knows the download
     * ([isDownload] then refuses it). Covers the gap between discard() and the
     * download's handle being registered (DownloadManager adds it in the
     * background, after waiting for an earlier copy to leave).
     */
    private val downloading = ExpiringKeys(DOWNLOAD_HOLD_MS)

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
            // A download of it is being added (see discard)
            if (key in streaming || downloading.contains(key, now())) return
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
                // From here on the session is pooled or closed, whatever throws
                var pooled = false
                try {
                    val warm = Warm(key, session, now(), episodeHint)
                    // Again: a download may have started while the torrent opened. Before the
                    // lock: it asks the download manager
                    val download = isDownload(key)
                    val evicted = synchronized(this@TorrentWarmer) {
                        val dropped = discarded.remove(key) || downloading.contains(key, now())
                        if (download || dropped || key in streaming || key in pool || !enabled()) {
                            null
                        } else {
                            pool[key] = warm
                            pooled = true
                            evictOverLimit()
                        }
                    }
                    // Null: a stream took it over meanwhile (it opened its own session), a
                    // download of it started, or warming was turned off (closed below)
                    if (evicted != null) {
                        evicted.forEach { closeKeepingData(it.session) }
                        // Usually the file list isn't known yet: maintain() tries again
                        prime(listOf(warm))
                    }
                } finally {
                    if (!pooled) closeKeepingData(session)
                }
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
            taken.remove(key)?.let { old ->
                closingTaken += old
                scope.launch { closeTaken(old) }
            }
            taken[key] = warm
            scope.launch {
                delay(TAKE_GRACE_MS)
                val mine = synchronized(this@TorrentWarmer) {
                    // Moved to closingTaken in the same step: a release() from now on
                    // still marks it (see closeTaken)
                    (taken[key] === warm).also { if (it) { taken.remove(key); closingTaken += warm } }
                }
                // Not ours any more: a newer take() replaced it and closes it
                if (mine) closeTaken(warm)
            }
        }
        streaming += key
    }

    /**
     * The stream of [key] ended (or failed to start): it may be warmed again.
     * [deleteData]: the stream closes deleting its data (stream cache off); the
     * warm session it took over, if still open or closing, then deletes it too
     * (see [Warm.deleteData], [closeTaken]). No engine call: any thread.
     */
    @Synchronized
    fun release(key: String, deleteData: Boolean = false) {
        streaming -= key
        if (!deleteData) return
        taken[key]?.deleteData = true
        closingTaken.forEach { if (it.key == key) it.deleteData = true }
    }

    /**
     * Drop [key]'s warm torrent (a download of it is being added). Blocking: off
     * the main thread. [key] is not warmed again for [DOWNLOAD_HOLD_MS]: by then
     * the download manager knows the download, and [isDownload] refuses it.
     */
    fun discard(key: String) {
        val warm = synchronized(this) {
            downloading.add(key, now())
            // Still opening: close it when it's open instead of keeping it warm
            if (key in pending) discarded += key
            pool.remove(key)
        } ?: return
        closeKeepingData(warm.session)
    }

    /** Names in the stream folder used by warm torrents and the ones streams took over (keep them when trimming). */
    fun cacheEntries(): Set<String> {
        val sessions = synchronized(this) { (pool.values + taken.values + closingTaken).map { it.session } }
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

    /**
     * Close a warm session a stream took over (the caller moved it from
     * [taken] to [closingTaken] under the lock): as that stream asked (see
     * [release]).
     *
     * A release(deleteData = true) can land while this close is under way, after
     * the flag was read. The stream then closes deleting too, but the library
     * deletes only when the torrent's last session closes, and if that was this
     * one (closed keeping the data) nothing would delete it. So such a late
     * request opens the torrent once more and closes it deleting: if that is the
     * last session the data goes now; if the stream is still open, the stream
     * is the last and deletes it.
     */
    private fun closeTaken(warm: Warm) {
        val deleting = warm.deleteData
        runCatching { warm.session.close(deleteFiles = deleting) }
            .onFailure { Log.w(TAG, "Closing a warm torrent failed", it) }
        val late = synchronized(this) {
            closingTaken -= warm
            warm.deleteData && !deleting
        }
        if (late) {
            runCatching {
                streams.open(warm.session.magnet, prebufferBytes(), readAheadSeconds()).close(deleteFiles = true)
            }.onFailure { Log.w(TAG, "Deleting a warm torrent's data failed", it) }
        }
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
        /**
         * How long a discarded torrent isn't warmed (a download of it is being
         * added): well past the few seconds DownloadManager takes to register it.
         */
        const val DOWNLOAD_HOLD_MS = 60_000L
    }
}

/**
 * Keys that count as present for [ttlMs] after [add]; a repeated add extends
 * it. Plain values, not thread-safe: the caller locks. [now] in ms, any clock
 * as long as one instance always gets the same one.
 */
internal class ExpiringKeys(private val ttlMs: Long) {
    private val until = HashMap<String, Long>()

    fun add(key: String, now: Long) {
        // Expired ones go here: the map never grows past the keys of the last [ttlMs]
        until.values.removeAll { it <= now }
        until[key] = now + ttlMs
    }

    fun contains(key: String, now: Long): Boolean {
        val end = until[key] ?: return false
        if (now < end) return true
        until.remove(key)
        return false
    }
}
