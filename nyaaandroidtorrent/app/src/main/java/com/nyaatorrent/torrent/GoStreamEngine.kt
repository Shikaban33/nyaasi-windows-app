package com.nyaatorrent.torrent

import android.util.Log
import com.nyaatorrent.data.EXTRA_TRACKERS
import com.nyaatorrent.data.VIDEO_EXTENSIONS
import com.nyaatorrent.data.torrentKey
import io.github.shikaban33.torrentengine.FileFilter
import io.github.shikaban33.torrentengine.Preload
import io.github.shikaban33.torrentengine.TorrentClosedException
import io.github.shikaban33.torrentengine.TorrentEngineConfig
import io.github.shikaban33.torrentengine.TorrentStream
import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import io.github.shikaban33.torrentengine.TorrentEngine as GoEngine
import io.github.shikaban33.torrentengine.TorrentSession as GoSession
import io.github.shikaban33.torrentengine.TorrentSource as GoSource

/**
 * Streams through the shared `torrent-engine` library
 * (io.github.shikaban33:torrent-engine, anacrolix/torrent in Go, bound with
 * gomobile). Only this class and [GoStreamSession] know the library.
 *
 * What differs from the libtorrent streams it replaces:
 * - reads return bytes as their 16 KiB blocks arrive, before the whole piece
 *   is hash-checked;
 * - a torrent's data is one sparse blob `<cacheDir>/<infohash>.go/data`: no
 *   file of the torrent exists on disk under its own name, so there is no
 *   ".parts" file (the libtorrent ".parts" rule only applies to downloads);
 * - only video files ([STREAM_FILES], i.e. [VIDEO_EXTENSIONS]) are ever fetched: enforced again in Go.
 *
 * The Go core (and its native library) starts with the first [open], not with
 * the app. Downloads stay on libtorrent ([TorrentEngine]); watching one goes
 * through [StreamSession] on the download's own torrent.
 *
 * [cacheDir]: the stream cache folder (TorrentEngine.streamDir), pruned by
 * StreamCache; its `.meta` folder holds the .torrent files EpisodeList saved.
 * [stateDir]: the library's saved metadata (`meta/`) and DHT nodes.
 */
class GoStreamEngine(
    private val cacheDir: File,
    private val stateDir: File,
    /** Settings: read-ahead in seconds, for the library's default read-ahead (VLC's streams). */
    private val readAheadSeconds: () -> Int,
) {
    private val lock = Any()
    private var engine: GoEngine? = null

    private fun engine(): GoEngine = synchronized(lock) {
        engine ?: GoEngine.create(
            TorrentEngineConfig(
                cacheDir = cacheDir,
                stateDir = stateDir,
                // Videos only: nothing else of a torrent is ever downloaded
                fileFilter = STREAM_FILES,
                // The streams of the library's own HTTP server (VLC) read ahead this much;
                // ExoPlayer's reader follows the bitrate once the duration is known
                readAheadBytes = goEngineReadAheadBytes(readAheadSeconds()),
                extraTrackers = EXTRA_TRACKERS,
            ),
        ).also { engine = it }
    }

    /**
     * Open [magnet] for streaming. Returns at once (metadata may come later);
     * a .torrent saved by EpisodeList skips the metadata fetch from peers.
     * Blocking (reads that file, may start the engine): off the main thread.
     * Throws IOException (TorrentEngineException) when the engine can't open it.
     */
    fun open(magnet: String, prebufferBytes: Long, readAheadSeconds: Int): GoStreamSession {
        val key = torrentKey(magnet)
        val saved = runCatching {
            File(File(cacheDir, StreamSession.METADATA_DIR), "$key.torrent")
                .takeIf { it.isFile && it.length() <= MAX_TORRENT_BYTES }?.readBytes()
        }.getOrNull()
        // The library opens the magnet alone if those bytes aren't this torrent's
        val session = engine().openBlocking(GoSource.Magnet(magnet, saved))
        return GoStreamSession(session, key, magnet, prebufferBytes, readAheadSeconds)
    }

    /** Save the DHT nodes, so the next start finds peers faster. Never throws; off the main thread. */
    fun saveState() {
        runCatching { synchronized(lock) { engine }?.saveState() }
            .onFailure { Log.w(GO_LOG_TAG, "Saving the engine state failed", it) }
    }

    private companion object {
        const val MAX_TORRENT_BYTES = 10L * 1024 * 1024
    }
}

/**
 * One torrent streamed through the library. It is its own single reader: the
 * selected file's [TorrentStream] (ExoPlayer through TorrentDataSource); VLC
 * gets the library's own URL ([streamUrl]).
 */
class GoStreamSession internal constructor(
    private val torrent: GoSession,
    override val key: String,
    override val magnet: String,
    prebufferBytes: Long,
    private val readAheadSeconds: Int,
) : StreamingSession {
    @Volatile override var closed: Boolean = false
        private set
    override val inStreamCache: Boolean = true

    /** The selected file and its reader, published together (see [select]). */
    private class Selected(val file: VideoFile, val reader: TorrentStream)

    @Volatile private var selected: Selected? = null

    override val file: VideoFile? get() = selected?.file

    /**
     * The torrent's folder in the stream cache, read once here (it is fixed per
     * torrent): [cacheEntry] is then no engine call, safe on the main thread.
     * The constructor runs off the main thread (GoStreamEngine.open).
     */
    private val entry: String = torrent.cacheEntry

    private val prebuffer = goPrebufferBytes(prebufferBytes)

    /** Guards the selection and the preloads. Engine calls under it are short (no waiting). */
    private val lock = Any()
    /**
     * The playing file's start: head and resume point, fetched like a playing stream.
     * No tail (head only, like TorrServer): the engine is reader-driven, so an index
     * at the end (MKV cues, MP4 moov) is fetched when the player reads it.
     */
    private var start: Preload? = null
    /** Next-episode preloads by file index (null: it failed, don't retry every tick). */
    private val prefetches = HashMap<Int, Preload?>()

    /** When the read in progress started (ms, [now]); 0 while none waits. */
    @Volatile private var readSince = 0L

    /**
     * The player waits for data (buffering while it should play). VLC reads
     * through the library's HTTP server, not [read], so [readSince] never
     * tells; this does (see [setPlayerWaiting]).
     */
    @Volatile private var playerWaiting = false

    // Stall watchdog (see checkHealth), guarded by healthLock
    private val healthLock = Any()
    private val stall = GoStallWatch()
    private var nextHealthCheck = Long.MIN_VALUE / 2
    @Volatile private var problem = ""

    override fun hasMetadata(): Boolean = !closed && torrent.hasMetadata

    override fun name(): String = torrent.name ?: "Unknown"

    override fun videoFiles(): List<VideoFile> =
        goVideoFiles(torrent.files().map { VideoFile(it.index, it.path, it.size) })

    override fun select(video: VideoFile, startFraction: Float) {
        synchronized(lock) {
            if (closed) throw StreamClosedException()
            // The new reader first: a read in flight keeps the old one until the swap.
            // Throws TorrentEngineException (an IOException): shown on the player's error
            // card. Nothing is cancelled before it opened: a failed open leaves the
            // playing episode its start preload and the next one its prefetch
            // The floor until the player knows the duration (setDuration)
            val r = torrent.openStream(video.index, goReadAheadFloor(prebuffer))
            start?.cancel()
            start = null
            // The next episode's background preload becomes the real thing
            prefetches.remove(video.index)?.cancel()
            val (resumeAt, resumeBytes) = goResumeRange(video.size, startFraction, prebuffer)
            start = runCatching {
                torrent.preload(video.index, prebuffer, 0, resumeAt, resumeBytes, background = false)
            }.onFailure { Log.w(GO_LOG_TAG, "Stream $key: preload failed", it) }.getOrNull()
            // File and reader in one step, then the old reader goes: a read on it
            // carries on with the new one (same file) or ends "Episode changed"
            val old = selected
            selected = Selected(video, r)
            old?.reader?.close()
        }
        playerWaiting = false
        synchronized(healthLock) {
            stall.reset()
            problem = ""
            nextHealthCheck = Long.MIN_VALUE / 2
        }
    }

    override fun prefetch(video: VideoFile) {
        synchronized(lock) {
            if (closed || video.index == file?.index || prefetches.containsKey(video.index)) return
            prefetches[video.index] = runCatching {
                // Head only too: the end is read on demand once that episode plays
                torrent.preload(video.index, prebuffer, 0, 0, 0, background = true)
            }.onFailure { Log.w(GO_LOG_TAG, "Stream $key: preloading file ${video.index} failed", it) }.getOrNull()
        }
    }

    /**
     * Engine call (the reader's read-ahead): off the main thread. Ignored once
     * closed, and unless [video] is still the selected file (checked under the
     * lock [select] swaps it under).
     */
    override fun setDuration(video: VideoFile, durationMs: Long) {
        if (durationMs <= 0) return
        synchronized(lock) {
            if (closed) return
            val s = selected ?: return
            if (!goDurationApplies(video.index, s.file.index)) return
            // The library's bitrate rule: readAheadSeconds of video at size / duration, within floor..cap
            s.reader.setReadAheadSeconds(
                readAheadSeconds, durationMs, minBytes = goReadAheadFloor(prebuffer), maxBytes = GO_MAX_READ_AHEAD,
            )
        }
    }

    override fun setPlayerWaiting(waiting: Boolean) {
        playerWaiting = waiting
    }

    override fun bufferStatus(): BufferStatus {
        if (closed) return BufferStatus()
        val problem = checkHealth()
        val s = torrent.stats()
        val video = file
            ?: return BufferStatus(peers = s.peers, seeds = s.seeds, speedBytes = s.downloadBytesPerSecond, problem = problem)
        val p = synchronized(lock) { start }
        return goBufferStatus(
            hasPreload = p != null,
            preloadDone = p?.doneBytes ?: 0,
            preloadTotal = p?.totalBytes ?: 0,
            fileSize = video.size,
            fileDone = torrent.fileBytesCompleted(video.index),
            peers = s.peers,
            seeds = s.seeds,
            speed = s.downloadBytesPerSecond,
            problem = problem,
        )
    }

    override fun checkHealth(): String {
        val video = file
        if (closed || video == null) return problem
        synchronized(healthLock) {
            val now = now()
            if (now < nextHealthCheck) return problem
            nextHealthCheck = now + HEALTH_CHECK_EVERY_MS
            val s = torrent.stats()
            val p = synchronized(lock) { start }
            // Something waits for data: a read blocked for a while, the start still
            // coming, or the player buffering (VLC: its reads go through the HTTP server)
            val wantsData = goWantsData(
                now = now,
                readSince = readSince,
                readWaitMs = READ_WAIT_MS,
                startPending = p != null && !p.isDone,
                playerWaiting = playerWaiting,
            )
            val health = stall.check(
                now = now,
                peers = s.peers,
                speed = s.downloadBytesPerSecond,
                bytesDone = s.bytesCompleted,
                wantsData = wantsData,
                complete = torrent.fileBytesCompleted(video.index) >= video.size,
            )
            if (health.reannounce && !closed) {
                Log.w(GO_LOG_TAG, "Stream $key gets no data, looking for peers again")
                torrent.reannounce()
            }
            // The engine's own trouble (e.g. its core couldn't start) comes first
            problem = s.problem ?: health.problem
            return problem
        }
    }

    override fun read(position: Long, buffer: ByteArray, offset: Int, length: Int): Int {
        if (length <= 0) return 0
        // For the stall watchdog: the player waits for data
        readSince = now()
        try {
            return readSelected(position, buffer, offset, length)
        } finally {
            readSince = 0L
        }
    }

    private fun readSelected(position: Long, buffer: ByteArray, offset: Int, length: Int): Int {
        if (closed) throw StreamClosedException()
        // The file and its reader come as one pair: never one without the other
        var s = selected ?: throw IOException("No file selected")
        val index = s.file.index
        while (true) {
            if (closed) throw StreamClosedException()
            try {
                // Blocks until the bytes arrive; interrupt -> InterruptedIOException
                return s.reader.read(position, buffer, offset, length)
            } catch (e: InterruptedIOException) {
                throw e
            } catch (e: TorrentClosedException) {
                // The reader was closed: by close(), or by select() swapping it
                if (closed) throw StreamClosedException()
                val current = selected
                when (goAfterReaderClosed(index, current?.file?.index, swapped = current != null && current !== s)) {
                    GoReadRetry.RETRY -> s = current!!
                    GoReadRetry.EPISODE_CHANGED -> throw IOException("Episode changed")
                    GoReadRetry.FAIL -> throw IOException(e.message ?: "Read failed", e)
                }
            }
        }
    }

    override fun cacheEntry(): String = entry

    override fun cacheEntries(): Set<String> = setOf(entry)

    /** The library's loopback URL, already fully percent-encoded (spaces, brackets, non-ASCII names). */
    override fun streamUrl(video: VideoFile): String = torrent.streamUrl(video.index)

    override fun close(deleteFiles: Boolean) {
        synchronized(lock) {
            if (closed) return
            closed = true
            selected?.reader?.close()
            selected = null
            start?.cancel()
            start = null
            prefetches.values.forEach { it?.cancel() }
            prefetches.clear()
        }
        runCatching { torrent.close(deleteData = deleteFiles) }
            .onFailure { Log.w(GO_LOG_TAG, "Closing stream $key failed", it) }
    }

    private fun now() = System.nanoTime() / 1_000_000

    private companion object {
        const val HEALTH_CHECK_EVERY_MS = 2_000L
        /** A read waiting this long means the player wants data that isn't coming. */
        const val READ_WAIT_MS = 1_000L
    }
}

private const val GO_LOG_TAG = "GoStreamEngine"

// ── Pure helpers (unit-tested in GoStreamEngineTest) ─────────────────────────

private const val MB = 1024L * 1024

/** Read-ahead bounds: at least this much after the playing position... */
internal const val GO_MIN_READ_AHEAD = 16 * MB

/** ...and at most this much, whatever the bitrate. */
internal const val GO_MAX_READ_AHEAD = 256 * MB

/** The buffer setting as bytes fetched before playback (at least 1 MB, as StreamSession). */
internal fun goPrebufferBytes(setting: Long): Long = maxOf(MB, setting)

/**
 * The files a stream may fetch, list and serve: videos ([VIDEO_EXTENSIONS]), by the library's own
 * rule (only the last extension counts, so "x.mkv.exe" is no video). The engine is created with it.
 */
internal val STREAM_FILES: FileFilter = FileFilter.extensions(VIDEO_EXTENSIONS)

/** Playable video files in episode order: no other files, no empty ones (the library won't serve those). */
internal fun goVideoFiles(files: List<VideoFile>): List<VideoFile> =
    orderEpisodes(files.filter { it.size > 0 && STREAM_FILES.allows(it.path) })

/**
 * The least read-ahead after the playing position: max(16 MB, 3 x the prebuffer), as in
 * StreamSession. Before the duration is known it is the read-ahead; after, the library
 * follows the bitrate ([TorrentStream.setReadAheadSeconds]) within this and 256 MB.
 */
internal fun goReadAheadFloor(prebufferBytes: Long): Long = maxOf(GO_MIN_READ_AHEAD, 3 * prebufferBytes)

/**
 * The library's default read-ahead (its HTTP server's streams, i.e. VLC),
 * fixed when the engine starts: [seconds] at about 1 MB/s (a typical
 * 1080p episode), within 16..256 MB.
 */
internal fun goEngineReadAheadBytes(seconds: Int): Long =
    (seconds.coerceAtLeast(1) * MB).coerceIn(GO_MIN_READ_AHEAD, GO_MAX_READ_AHEAD)

/**
 * Where a resumed file is fetched from too, as (offset, bytes); (0, 0) when
 * starting at the beginning. Backs off half the prebuffer from the estimate
 * (time / duration is rough), as StreamSession does.
 */
internal fun goResumeRange(fileSize: Long, startFraction: Float, prebufferBytes: Long): Pair<Long, Long> {
    if (startFraction <= 0f || startFraction >= 1f || fileSize <= 0) return 0L to 0L
    val estimate = (fileSize * startFraction.toDouble()).toLong()
    val at = (estimate - prebufferBytes / 2).coerceIn(0, fileSize - 1)
    if (at == 0L) return 0L to 0L // inside the head anyway
    return at to prebufferBytes
}

/**
 * The library's numbers as the player's [BufferStatus], once a file is
 * selected. Ready when the start preload (head and resume point) is here,
 * when there is no preload (it failed: the player's reads fetch the data), or
 * when the whole file is cached.
 */
internal fun goBufferStatus(
    hasPreload: Boolean,
    preloadDone: Long,
    preloadTotal: Long,
    fileSize: Long,
    fileDone: Long,
    peers: Int,
    seeds: Int,
    speed: Long,
    problem: String,
): BufferStatus {
    val needed = maxOf(preloadTotal, 0)
    val complete = fileSize > 0 && fileDone >= fileSize
    return BufferStatus(
        doneBytes = if (complete) needed else preloadDone.coerceIn(0, needed),
        neededBytes = needed,
        ready = !hasPreload || preloadDone >= needed || complete,
        peers = peers,
        seeds = seeds,
        speedBytes = speed,
        downloadedPercent = if (fileSize > 0) (fileDone * 100f / fileSize).coerceIn(0f, 100f) else 0f,
        problem = problem,
    )
}

/**
 * Whether something waits for data, for the stall watchdog: a read (ExoPlayer,
 * through [GoStreamSession.read]) blocked for [readWaitMs] or more ([readSince]
 * its start, 0 for none), the start preload still coming, or the player
 * buffering while it should play ([playerWaiting]: the only sign for VLC,
 * whose reads go through the library's HTTP server). Whether data flows is
 * [GoStallWatch]'s part (speed, or the torrent's verified bytes growing).
 */
internal fun goWantsData(
    now: Long,
    readSince: Long,
    readWaitMs: Long,
    startPending: Boolean,
    playerWaiting: Boolean,
): Boolean = (readSince != 0L && now - readSince >= readWaitMs) || startPending || playerWaiting

/** What a read does when its reader was closed under it (see [goAfterReaderClosed]). */
internal enum class GoReadRetry { RETRY, EPISODE_CHANGED, FAIL }

/**
 * A read on file [readIndex] found its reader closed while the session is
 * open. [selectedIndex]: the file selected now (null: none); [swapped]: a new
 * reader was published since the read began. The same file again: read on
 * with the new reader. Another file: the read was for the old episode.
 * Files are compared by index, never by identity.
 */
internal fun goAfterReaderClosed(readIndex: Int, selectedIndex: Int?, swapped: Boolean): GoReadRetry = when {
    selectedIndex == null -> GoReadRetry.FAIL
    selectedIndex != readIndex -> GoReadRetry.EPISODE_CHANGED
    swapped -> GoReadRetry.RETRY
    else -> GoReadRetry.FAIL
}

/**
 * Whether a duration the player learned for file [forIndex] may set the
 * read-ahead of the file selected now ([selectedIndex]): only the same file.
 * The duration of the previous episode, arriving after a switch, is dropped.
 */
internal fun goDurationApplies(forIndex: Int, selectedIndex: Int?): Boolean =
    selectedIndex != null && forIndex == selectedIndex

/** What [GoStallWatch.check] found: the message ("" when fine) and whether to ask for peers now. */
internal data class GoHealth(val problem: String, val reannounce: Boolean)

/**
 * The stall watchdog of a library stream, as StreamSession.checkPeers: after
 * [graceMs] without peers (or, while something waits for data, without data
 * from them), look for peers again every [reannounceEveryMs]. A stream that
 * wants nothing right now (read-ahead full, player paused) is not stalled:
 * the library only fetches what is read or preloaded. Plain values only.
 */
internal class GoStallWatch(
    private val graceMs: Long = 15_000L,
    private val reannounceEveryMs: Long = 30_000L,
) {
    private var stalledSince = -1L
    private var lastDone = -1L
    private var lastReannounce = Long.MIN_VALUE / 2

    /** [now] in ms (any monotonic clock); [bytesDone]: the torrent's verified bytes. */
    fun check(now: Long, peers: Int, speed: Long, bytesDone: Long, wantsData: Boolean, complete: Boolean): GoHealth {
        val moved = lastDone >= 0 && bytesDone != lastDone
        lastDone = bytesDone
        if (complete || (peers > 0 && (speed > 0 || moved || !wantsData))) {
            // The whole file is here, or data flows (or isn't needed)
            stalledSince = -1
            return GoHealth("", false)
        }
        if (stalledSince < 0) stalledSince = now
        if (now - stalledSince < graceMs) return GoHealth(if (peers > 0) "" else "no peers yet", false)
        val reannounce = now - lastReannounce >= reannounceEveryMs
        if (reannounce) lastReannounce = now
        return GoHealth(
            if (peers > 0) "peers send no data, looking for more" else "no peers, looking for more",
            reannounce,
        )
    }

    /** A new file was selected: start over. */
    fun reset() {
        stalledSince = -1
        lastDone = -1
    }
}
