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
import org.libtorrent4j.Priority
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentInfo
import java.io.File

/**
 * Gets torrents ready to play before Watch is pressed.
 *
 * When a result's details or episodes are opened, its torrent is added in the
 * background: the file list comes from Nyaa's .torrent, peers get connected and
 * the first few MB of the episode you'd watch (plus its end, where players read
 * the index) are fetched at the lowest priority. Watch then takes over that
 * torrent ([TorrentEngine.add] returns it) and starts almost at once.
 *
 * At most a few torrents are kept warm, each for a few minutes. Their data
 * stays in the stream cache folder and is trimmed with it.
 *
 * Torrents leave the pool and are removed from libtorrent inside the same
 * lock that [take] uses, so a stream can never get a torrent from
 * [TorrentEngine.add] that the warmer removes a moment later.
 */
class TorrentWarmer(
    private val engine: TorrentEngine,
    private val prebufferBytes: () -> Long,
    private val enabled: () -> Boolean,
) {
    private class Warm(val handle: TorrentHandle, var touched: Long, val episodeHint: String?, var primed: Boolean = false) {
        /** File priorities [prime] set, and the piece priorities to set once they took effect. */
        var files: Array<Priority>? = null
        var pieces: Array<Priority>? = null
    }

    // An exception here (libtorrent, the network) must not take the app down:
    // uncaught, it would end the process from this background thread
    private val scope = CoroutineScope(
        SupervisorJob() + Dispatchers.IO + CoroutineExceptionHandler { _, e -> Log.w(TAG, "Warm-up failed", e) },
    )
    private val pool = HashMap<String, Warm>()
    private val pending = HashSet<String>()
    /**
     * Torrents a stream has taken over (until [release]): never warmed again.
     * A warm-up started in the meantime would otherwise add the torrent first,
     * the stream would get that same torrent from [TorrentEngine.add], and the
     * warmer would later remove it (idle or evicted) under the playing stream.
     */
    private val streaming = HashSet<String>()
    /** Handles of warm torrents a stream took over: their files stay out of cache trimming. */
    private val taken = HashMap<String, TorrentHandle>()
    private val metaDir get() = File(engine.streamDir, StreamSession.METADATA_DIR)

    init {
        // Prime torrents whose file list just arrived; drop idle ones
        scope.launch {
            while (isActive) {
                delay(MAINTAIN_MS)
                runCatching { maintain() }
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
                if (engine.find(result.magnet) != null) return@launch // downloading or streaming
                val info = runCatching { EpisodeList.fetchTorrent(result, metaDir) }.getOrNull()
                    ?.takeIf { it.infoHash().toHex().equals(key, ignoreCase = true) }
                // engine.add() waits (sleeps) while an earlier copy of this torrent is
                // still being removed. Wait here, outside the lock: the main thread
                // takes it too (warm(), release()) and would freeze meanwhile
                engine.awaitRemoved(result.magnet)
                synchronized(this@TorrentWarmer) {
                    if (key in streaming) return@launch
                    // Never reuse a torrent that's already there (a stream or a download)
                    val handle = runCatching {
                        engine.add(result.magnet, engine.streamDir, info, dontDownload = true, reuse = false)
                    }.getOrNull() ?: return@launch
                    val warm = Warm(handle, now(), episodeHint)
                    pool[key] = warm
                    prime(warm)
                    evictOverLimit().forEach { engine.remove(it.handle, deleteFiles = false) }
                }
            } finally {
                synchronized(this@TorrentWarmer) { pending.remove(key) }
            }
        }
    }

    /** Stop managing [key]'s torrent: a stream is taking it over (see [release]). */
    @Synchronized
    fun take(key: String) {
        pool.remove(key)?.let { taken[key] = it.handle }
        streaming += key
    }

    /** The stream of [key] ended (or failed to start): it may be warmed again. */
    @Synchronized
    fun release(key: String) {
        streaming -= key
        taken.remove(key)
    }

    /** Drop [key]'s warm torrent and wait (briefly) until libtorrent removed it. */
    fun discard(key: String, magnet: String) {
        synchronized(this) {
            val warm = pool.remove(key) ?: return
            engine.remove(warm.handle, deleteFiles = false)
        }
        repeat(30) {
            if (engine.find(magnet) == null) return
            Thread.sleep(100)
        }
    }

    /**
     * Names in the stream folder used by warm torrents and the ones streams took
     * over (keep them when trimming): the torrent's top-level file or folder and
     * libtorrent's ".<hash>.parts" file, where pieces of unwanted files are kept.
     */
    fun cacheEntries(): Set<String> {
        val handles = synchronized(this) { pool.values.map { it.handle } + taken.values }
        return handles.flatMap { h ->
            listOfNotNull(
                // getName(), not status().name(): libtorrent 2 only fills the
                // status's name when asked (query_name), so that one is always ""
                // and cache trimming deleted the warm torrent's files
                runCatching { h.takeIf { it.isValid }?.getName()?.ifBlank { null } }.getOrNull(),
                TorrentEngine.partFileName(h),
            )
        }.toSet()
    }

    private fun maintain() {
        synchronized(this) {
            val on = enabled()
            val old = pool.filterValues { !on || now() - it.touched > IDLE_MS }
            old.keys.forEach { pool.remove(it) }
            // Removed inside the lock: see the class comment
            old.values.forEach { engine.remove(it.handle, deleteFiles = false) }
            pool.values.filter { !it.primed }.forEach { prime(it) }
            pool.values.forEach { applyPieces(it) }
        }
    }

    /**
     * Ask for the start and end of the episode you'd most likely watch.
     *
     * The files those pieces touch get LOW (the rest IGNORE), and then only the
     * wanted pieces stay wanted (see [applyPieces]). Pieces of an IGNORE file go
     * to libtorrent's ".parts" file instead, and when Watch raises the episode's
     * priority, libtorrent copies them out of it: a half-downloaded piece fails
     * that copy, libtorrent sets an error and pauses the torrent, and the stream
     * waits with 0 peers forever.
     */
    private fun prime(warm: Warm) {
        runCatching {
            if (!warm.handle.status().hasMetadata()) return // magnet only: wait for peers
            // Not owned (it points into libtorrent's torrent): only used right here,
            // under the lock, while the torrent can't be removed
            val info: TorrentInfo = warm.handle.torrentFile() ?: return
            val videos = StreamSession.videoFilesOf(info)
            val video = videos.firstOrNull { it.path == warm.episodeHint } ?: videos.firstOrNull()
            if (video != null) {
                val wanted = pieceRange(info, video, 0, prebufferBytes()) +
                    pieceRange(info, video, maxOf(0L, video.size - StreamSession.TAIL_SIZE), StreamSession.TAIL_SIZE)
                val files = Priority.array(Priority.IGNORE, info.numFiles())
                StreamSession.filesTouching(info, wanted).forEach { files[it] = Priority.LOW }
                val pieces = Priority.array(Priority.IGNORE, info.numPieces())
                wanted.forEach { pieces[it] = Priority.LOW }
                warm.files = files
                warm.pieces = pieces
                warm.handle.prioritizeFiles(files)
                applyPieces(warm)
            }
        }
        warm.primed = true
    }

    /**
     * Set [prime]'s piece priorities. libtorrent resets every piece priority when
     * new file priorities take effect (after a disk job, a moment later), so this
     * waits until the torrent reports them (retried by [maintain]).
     */
    private fun applyPieces(warm: Warm) {
        val files = warm.files ?: return
        val pieces = warm.pieces ?: return
        runCatching {
            if (warm.handle.filePriorities().contentEquals(files)) {
                warm.handle.prioritizePieces(pieces)
                warm.pieces = null
            }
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

    private fun pieceRange(info: TorrentInfo, video: VideoFile, offset: Long, length: Long): Set<Int> {
        val end = minOf(offset + length, video.size) - 1
        if (end < offset) return emptySet()
        val first = info.mapFile(video.index, offset, 1).piece()
        val last = info.mapFile(video.index, end, 1).piece()
        return (first..last).toSet()
    }

    private fun now() = System.currentTimeMillis()

    private companion object {
        const val TAG = "TorrentWarmer"
        const val MAX_WARM = 3
        const val IDLE_MS = 5 * 60_000L
        const val MAINTAIN_MS = 2_000L
    }
}
