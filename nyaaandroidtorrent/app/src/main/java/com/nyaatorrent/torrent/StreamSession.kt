package com.nyaatorrent.torrent

import android.util.Log
import com.nyaatorrent.data.isVideoName
import com.nyaatorrent.data.torrentKey
import org.libtorrent4j.Priority
import org.libtorrent4j.TorrentFlags
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentInfo
import org.libtorrent4j.TorrentStatus
import org.libtorrent4j.swig.torrent_flags_t
import org.libtorrent4j.swig.torrent_info
import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import java.io.RandomAccessFile

class StreamClosedException : IOException("Stream closed")

data class VideoFile(val index: Int, val path: String, val size: Long) {
    val name: String get() = path.substringAfterLast('/').substringAfterLast('\\')
}

/** What the player needs before it can start, and how the torrent is doing. */
data class BufferStatus(
    val doneBytes: Long = 0,
    val neededBytes: Long = 0,
    val ready: Boolean = false,
    val peers: Int = 0,
    val seeds: Int = 0,
    val speedBytes: Long = 0,
    val downloadedPercent: Float = 0f,
    /** Why the stream gets no data and what is being done about it ("" when fine), see [StreamSession.checkHealth]. */
    val problem: String = "",
)

/**
 * Downloads a torrent's video in playback order and reads it while it downloads.
 *
 * Only the chosen video file is downloaded, rarest pieces first like a normal
 * download (the most out of every peer). When the player asks for bytes at
 * some offset, [read] gives the pieces covering it (plus a read-ahead window)
 * short deadlines so libtorrent fetches them first, waits until the needed
 * piece is on disk and returns the bytes. Seeking just moves the deadlines.
 *
 * A port of the desktop app's streaming engine, stall recovery included
 * ([checkHealth]).
 *
 * The app uses it to watch a download in progress (on the download's own
 * torrent, `existing`). New streams go through the torrent-engine library
 * instead ([GoStreamSession]).
 */
class StreamSession(
    private val engine: TorrentEngine,
    override val magnet: String,
    val saveDir: File,
    prebufferBytes: Long,
    private val readAheadSeconds: Int,
    /** Use a torrent that is already downloading (never deleted on close). */
    existing: TorrentHandle? = null,
) : StreamingSession {
    override val key = torrentKey(magnet)
    private val metaFile = File(saveDir, "$METADATA_DIR/$key.torrent")
    /** False for a download being watched: its priorities, pauses and data are not ours. */
    private val ownsTorrent = existing == null
    /** A download being watched keeps its data in the download folder. */
    override val inStreamCache: Boolean get() = ownsTorrent
    val handle: TorrentHandle = existing
        // Also takes over a warm torrent (see TorrentWarmer): add() returns it
        ?: engine.add(magnet, saveDir, TorrentEngine.loadMetadata(metaFile), dontDownload = true)

    @Volatile override var file: VideoFile? = null
        private set
    @Volatile override var closed = false
        private set

    private val prebuffer = maxOf(MB, prebufferBytes)
    @Volatile private var readAhead = maxOf(READ_AHEAD, 3 * prebuffer)
    @Volatile private var lastReadEnd = 0L // used to detect seeks
    @Volatile private var startOffset = 0L // where playback starts (resume point)
    @Volatile private var prioritizedPiece = -1 // piece the deadlines were last set from
    @Volatile private var prefetched = -1 // file index of the preloaded next episode
    @Volatile private var prefetchSent = false // its deadlines are set (dropped by seeks)
    @Volatile private var waitingPiece = -1 // piece a read is waiting for (see rerequestLaggingPieces)

    /**
     * Guards priorities and stall recovery: [select], [prefetch], [checkHealth]
     * and the plan below run on different threads. Never held while waiting.
     */
    private val stateLock = Any()
    /** Piece priorities to set once libtorrent applied the file priorities (see [applyPiecePlan]). */
    private class PiecePlan(val files: Array<Priority>, val pieces: Array<Priority>?, val probe: Int) {
        var appliedAt = -1L
    }
    @Volatile private var piecePlan: PiecePlan? = null
    /** Files this stream (or the warm-up before it) ever wanted: never set back to IGNORE (see [applyFilePriorities]). */
    private val everWanted = HashSet<Int>()
    private var everWantedLoaded = false

    private var info: TorrentInfo? = null
    private var raf: RandomAccessFile? = null
    private var rafFile: File? = null
    private val fileLock = Any()

    // Stall recovery (see checkHealth), guarded by stateLock
    /** Why the stream is stuck, "" when it's fine. Updated by [checkHealth]. */
    @Volatile var problem: String = ""
        private set
    private var nextHealthCheck = Long.MIN_VALUE / 2
    private var retries = 0
    private var lastRetry = Long.MIN_VALUE / 2
    private var rechecking = false
    private var stalledSince = -1L
    private var lastDownloaded = -1L
    private var lastReannounce = Long.MIN_VALUE / 2
    private var lastWriteRetry = Long.MIN_VALUE / 2
    private var lagging: Set<Int> = emptySet()
    private var laggingSince = 0L

    // ── Metadata and file selection ──────────────────────────────────────────

    override fun hasMetadata(): Boolean = runCatching { handle.status().hasMetadata() }.getOrDefault(false)

    // getName(): libtorrent 2 only fills status().name() when asked (query_name)
    override fun name(): String = runCatching { handle.getName() }.getOrNull()?.ifBlank { null } ?: "Unknown"

    /** Video files sorted by path. Requires metadata. */
    override fun videoFiles(): List<VideoFile> =
        // No priority changes here: the torrent was added with nothing wanted,
        // or is a warm one fetching the episode's start. Unwanting every file
        // made libtorrent call it finished and drop its seeds right before
        // select() wanted the episode
        videoFilesOf(torrentInfo())

    /**
     * Start streaming [video] (or switch to it); other files are skipped.
     * [startFraction] (0-1) is roughly where playback will start (resuming):
     * that part is downloaded before playback too.
     */
    override fun select(video: VideoFile, startFraction: Float) {
        handle.clearPieceDeadlines() // drop the previous file's urgent pieces
        lastReadEnd = 0
        prioritizedPiece = -1
        prefetched = -1
        prefetchSent = false
        synchronized(fileLock) { closeFile() }
        // Back off a little: the resume estimate (time / duration) is rough
        val estimate = (video.size * startFraction.coerceIn(0f, 1f)).toLong()
        startOffset = maxOf(0L, estimate - prebuffer / 2)
        synchronized(stateLock) {
            retries = 0
            stalledSince = -1
            lagging = emptySet()
            problem = ""
            val wasFinished = isFinished()
            file = video
            if (ownsTorrent) {
                applyFilePriorities(video)
            } else {
                // A running download fetches every file anyway: just this one first
                handle.filePriority(video.index, Priority.TOP_PRIORITY)
            }
            if (wasFinished) findPeers()
        }
        prioritizeStart(video)
    }

    /**
     * Download the playing episode (and the preloaded one), nothing else.
     *
     * The files sharing their first or last piece get LOW with every other
     * piece of theirs IGNORE, not file priority IGNORE: libtorrent keeps what
     * it gets of IGNORE files in its ".parts" file and copies it out when the
     * file is wanted later, and that copy fails on a piece still half done
     * (file_too_short): libtorrent sets an error and pauses the torrent, which
     * never gets peers again. Files wanted earlier (the previous episode, the
     * warm-up's files) stay LOW the same way, so blocks still on their way
     * when the episode changes don't land in ".parts" either.
     */
    private fun applyFilePriorities(video: VideoFile) {
        val ti = torrentInfo()
        val fs = ti.files()
        val numFiles = ti.numFiles()
        if (!everWantedLoaded) {
            // A warm torrent's primed files (TorrentWarmer) have data too
            runCatching {
                handle.filePriorities().forEachIndexed { i, p -> if (p != Priority.IGNORE) everWanted += i }
            }
            everWantedLoaded = true
        }
        val wanted = LinkedHashMap<Int, Priority>()
        prefetched.takeIf { it in 0 until numFiles && it != video.index }?.let { wanted[it] = Priority.TWO }
        wanted[video.index] = Priority.TOP_PRIORITY
        val plan = planPriorities(
            numFiles = numFiles,
            numPieces = ti.numPieces(),
            wanted = wanted,
            everWanted = everWanted,
            ignore = Priority.IGNORE,
            low = Priority.LOW,
            filePieces = { filePieces(ti, it) },
            filesTouching = { filesTouching(ti, it) },
            isPadFile = { fs.padFileAt(it) },
        )
        val files: Array<Priority> = plan.files.toTypedArray()
        val pieces: Array<Priority> = plan.pieces.toTypedArray()
        val kept = plan.kept
        everWanted += wanted.keys
        everWanted += kept
        handle.prioritizeFiles(files)
        // Without LOW files the file priorities alone are right: the plan then
        // only re-sends the deadlines once they apply
        piecePlan = PiecePlan(files, if (kept.isEmpty()) null else pieces, plan.probe)
        applyPiecePlan()
    }

    /** First..last piece of file [index], null for an empty file. */
    private fun filePieces(ti: TorrentInfo, index: Int): IntRange? {
        val size = ti.files().fileSize(index)
        if (size <= 0) return null
        return ti.mapFile(index, 0, 1).piece()..ti.mapFile(index, size - 1, 1).piece()
    }

    /**
     * Set the piece priorities [applyFilePriorities] planned. libtorrent resets
     * every piece priority when new file priorities take effect (after a disk
     * job, a moment later), so this waits until the torrent reports those file
     * priorities, and checks a second later that they held (when the file
     * priorities didn't change, that reset can come after this). Called from
     * [bufferStatus] and [checkHealth] (every second while the player is open).
     */
    private fun applyPiecePlan() {
        synchronized(stateLock) {
            val plan = piecePlan ?: return
            runCatching {
                val now = now()
                if (plan.appliedAt < 0) {
                    if (!handle.filePriorities().contentEquals(plan.files)) return
                    plan.pieces?.let { handle.prioritizePieces(it) }
                    plan.appliedAt = now
                    if (plan.pieces == null || plan.probe < 0) piecePlan = null
                    resendDeadlines()
                } else if (now - plan.appliedAt >= PLAN_VERIFY_MS) {
                    if (handle.piecePriority(plan.probe) == Priority.IGNORE) {
                        piecePlan = null
                    } else {
                        plan.pieces?.let { handle.prioritizePieces(it) }
                        plan.appliedAt = now
                        resendDeadlines()
                    }
                }
            }
        }
    }

    /**
     * Deadlines again after priority changes (a deadline on a piece that was
     * unwanted at the time may not stick): the playing part, and the preloaded
     * episode on the next [prefetch] call.
     */
    private fun resendDeadlines() {
        val video = file ?: return
        prioritizedPiece = -1
        prefetchSent = false
        if (lastReadEnd > 0) prioritize(lastReadEnd, readAhead) else prioritizeStart(video)
    }

    /** Deadlines for what the player reads first: the end, then the start (and the resume point). */
    private fun prioritizeStart(video: VideoFile) {
        prioritize(maxOf(0L, video.size - TAIL_SIZE), TAIL_SIZE, firstMs = 0, video = video)
        prioritize(0, maxOf(prebuffer, readAhead), video = video)
        if (startOffset > 0) prioritize(startOffset, prebuffer, video = video)
    }

    /** Nothing left to download (no file wanted yet, or the wanted ones are done). */
    private fun isFinished(): Boolean = runCatching { handle.status(true).isFinished }.getOrDefault(false)

    /**
     * Ask trackers and the DHT for peers now. Needed after a finished torrent
     * wants data again: while finished it didn't connect to seeds, and the
     * next regular announce can be half an hour away.
     */
    private fun findPeers() {
        runCatching {
            handle.forceReannounce()
            handle.forceDHTAnnounce()
            if (ownsTorrent && handle.status(true).numPeers() == 0) engine.reconnectKnownPeers(handle)
        }
    }

    // ── Reading ──────────────────────────────────────────────────────────────

    /**
     * Read up to [length] bytes at [position] into [buffer], waiting for them
     * to download. Returns the count (never past the end of the current
     * piece) or -1 at the end of the file.
     */
    override fun read(position: Long, buffer: ByteArray, offset: Int, length: Int): Int {
        if (closed) throw StreamClosedException()
        val video = file ?: throw IOException("No file selected")
        var count = minOf(length.toLong(), video.size - position).toInt()
        if (count <= 0) return -1
        // Our own copy (see torrentInfo): safe to use while close() removes the torrent
        val ti = torrentInfo()
        val request = ti.mapFile(video.index, position, 1)
        val piece = request.piece()
        count = minOf(count, ti.pieceSize(piece) - request.start())

        if (position !in lastReadEnd..lastReadEnd + readAhead) {
            // The player jumped (seek, or reading the file's index): drop the old
            // deadlines so they don't compete with what is needed now
            try {
                handle.clearPieceDeadlines()
            } catch (e: RuntimeException) {
                throw StreamClosedException()
            }
            prioritizedPiece = -1
            prefetchSent = false // its deadlines went too: prefetch() sends them again
        }
        // Deadlines only need refreshing when playback reaches a new piece:
        // doing it on every (often tiny) read made reading crawl
        if (piece != prioritizedPiece) {
            prioritize(position, readAhead)
            prioritizedPiece = piece
        }
        while (true) {
            awaitPiece(video, piece, position)
            val read = readFromDisk(video, position, buffer, offset, count)
            if (read == count) {
                lastReadEnd = position + read
                return read
            }
            // libtorrent has the piece but the file doesn't (deleted by cache
            // trimming or cut short behind its back): check the data again, so
            // what's gone is downloaded again, and wait for the piece again
            if (!recheck("downloaded data is missing from the disk")) {
                throw IOException("Could not read ${video.name} at $position")
            }
        }
    }

    private fun awaitPiece(video: VideoFile, piece: Int, position: Long) {
        if (havePiece(piece)) return
        waitingPiece = piece
        try {
            var lastRefresh = System.currentTimeMillis()
            while (!havePiece(piece)) {
                if (closed) throw StreamClosedException()
                // Another episode was chosen: this piece may never come now
                if (file !== video) throw IOException("Episode changed")
                if (System.currentTimeMillis() - lastRefresh > DEADLINE_REFRESH_MS) {
                    prioritize(position, readAhead)
                    lastRefresh = System.currentTimeMillis()
                }
                pause()
            }
        } finally {
            if (waitingPiece == piece) waitingPiece = -1
        }
    }

    /** Wait a moment; the player cancels loads by interrupting the thread. */
    private fun pause() {
        try {
            Thread.sleep(POLL_MS)
        } catch (e: InterruptedException) {
            throw InterruptedIOException("Read cancelled")
        }
    }

    private fun havePiece(piece: Int): Boolean =
        try {
            handle.havePiece(piece)
        } catch (e: RuntimeException) {
            throw StreamClosedException() // "invalid torrent handle": closed while waiting
        }

    /** Reads [count] bytes, or fewer when the file is missing or too short after retrying a few seconds. */
    private fun readFromDisk(video: VideoFile, position: Long, buffer: ByteArray, offset: Int, count: Int): Int {
        val path = File(saveDir, video.path)
        var best = 0
        // The piece is verified, but the file write can lag a moment behind
        repeat(DISK_RETRIES) {
            if (closed) throw StreamClosedException()
            val n = synchronized(fileLock) {
                runCatching {
                    // Reopened per file: a read of the previous episode still
                    // running after select() must not leave its file here
                    val f = raf?.takeIf { rafFile == path }
                        ?: RandomAccessFile(path, "r").also { closeFile(); raf = it; rafFile = path }
                    f.seek(position)
                    var total = 0
                    while (total < count) {
                        val r = f.read(buffer, offset + total, count - total)
                        if (r <= 0) break
                        total += r
                    }
                    total
                }.getOrDefault(-1).also {
                    // Missing or short: open it again next time (it may have been
                    // deleted and written anew; the open one is the old file)
                    if (it != count) closeFile()
                }
            }
            if (n == count) return n
            best = maxOf(best, n)
            pause()
        }
        return best
    }

    /** Close the open episode file. Call with [fileLock] held. */
    private fun closeFile() {
        runCatching { raf?.close() }
        raf = null
        rafFile = null
    }

    /**
     * Preload what [video] (the next episode) needs before it can play: its
     * start and end. Low priority with late deadlines, so the playing episode
     * keeps coming first. Switching to it then starts at once.
     * Cheap to call repeatedly: it only re-sends deadlines a seek dropped.
     */
    override fun prefetch(video: VideoFile) {
        val current = file ?: return
        if (closed || video.index == current.index) return
        if (prefetched == video.index && prefetchSent) return
        runCatching {
            if (prefetched != video.index) {
                synchronized(stateLock) {
                    if (file !== current) return
                    prefetched = video.index
                    val wasFinished = isFinished()
                    // A running download fetches every file anyway: only add deadlines
                    if (ownsTorrent) applyFilePriorities(current)
                    if (wasFinished) findPeers() // the playing episode is fully downloaded
                }
            }
            prioritize(0, prebuffer, PREFETCH_DEADLINE_MS, video)
            prioritize(maxOf(0L, video.size - TAIL_SIZE), TAIL_SIZE, PREFETCH_DEADLINE_MS, video)
            prefetchSent = true
        }
    }

    /** Turn the read-ahead time into bytes using the episode's bitrate. */
    override fun setDuration(video: VideoFile, durationMs: Long) {
        if (durationMs <= 0) return
        // Under stateLock, as select() sets the file: only for the episode still selected
        synchronized(stateLock) {
            val current = file ?: return
            if (current.index != video.index) return
            val bytesPerSecond = current.size / (durationMs / 1000.0)
            readAhead = maxOf(READ_AHEAD, 3 * prebuffer, (bytesPerSecond * readAheadSeconds).toLong())
        }
    }

    /**
     * Progress on what the player needs before starting: the beginning of the
     * file (or the resume point) plus its end, where the index usually is.
     * Counts partly downloaded pieces too: pieces can be 16 MB.
     * Also runs [checkHealth]: [BufferStatus.problem] is its result.
     */
    override fun bufferStatus(): BufferStatus {
        if (!closed) applyPiecePlan()
        val problem = checkHealth()
        val st = runCatching { handle.status() }.getOrNull() ?: return BufferStatus()
        val video = file
        if (video == null || !st.hasMetadata()) {
            return BufferStatus(peers = st.numPeers(), seeds = st.numSeeds(), speedBytes = st.downloadRate().toLong())
        }
        val ti = torrentInfo()
        val pieces = startPieces(video)
        val needed = pieces.sumOf { ti.pieceSize(it).toLong() }
        val missing = runCatching { pieces.filterNot { handle.havePiece(it) }.toSet() }.getOrDefault(pieces)
        var done = needed - missing.sumOf { ti.pieceSize(it).toLong() }
        if (missing.isNotEmpty()) {
            runCatching {
                for (partial in handle.getDownloadQueue()) {
                    if (partial.pieceIndex() in missing && partial.blocksInPiece() > 0) {
                        val fraction = (partial.finished() + partial.writing()).toDouble() / partial.blocksInPiece()
                        done += (fraction * ti.pieceSize(partial.pieceIndex())).toLong()
                    }
                }
            }
        }
        val progress = runCatching { handle.fileProgress(TorrentHandle.PIECE_GRANULARITY)[video.index] }
            .getOrDefault(0L)
        return BufferStatus(
            doneBytes = done,
            neededBytes = needed,
            ready = missing.isEmpty(),
            peers = st.numPeers(),
            seeds = st.numSeeds(),
            speedBytes = st.downloadRate().toLong(),
            downloadedPercent = progress * 100f / maxOf(1L, video.size),
            problem = problem,
        )
    }

    /** Pieces needed before playback (see [bufferStatus]). */
    private fun startPieces(video: VideoFile): Set<Int> =
        (pieceRange(0, prebuffer, video) + pieceRange(startOffset, prebuffer, video) +
            pieceRange(maxOf(0, video.size - TAIL_SIZE), TAIL_SIZE, video)).toSet()

    // ── Stuck streams ────────────────────────────────────────────────────────

    /**
     * Notice a stream that stopped getting data and get it going again.
     * Cheap: call it often, it only looks every few seconds. Returns why the
     * stream is stuck (also kept in [problem]), "" when it's fine.
     * A download being watched is only reported on, never touched.
     */
    override fun checkHealth(): String {
        if (closed || file == null) return problem
        // Here too: in the background only this runs (bufferStatus() is skipped),
        // and a plan left waiting keeps whole neighbour files downloading
        applyPiecePlan()
        synchronized(stateLock) {
            val now = now()
            if (now < nextHealthCheck) return problem
            nextHealthCheck = now + HEALTH_CHECK_EVERY_MS
            problem = try {
                checkHealthNow(now)
            } catch (e: RuntimeException) {
                "" // closed meanwhile
            } catch (e: IOException) {
                ""
            }
            return problem
        }
    }

    /** Call with [stateLock] held. */
    private fun checkHealthNow(now: Long): String {
        val video = file ?: return ""
        val st = handle.status(true)
        val state = st.state()
        if (state == TorrentStatus.State.CHECKING_FILES || state == TorrentStatus.State.CHECKING_RESUME_DATA) {
            stalledSince = -1
            return "checking the downloaded data"
        }
        if (rechecking) { // a recheck we started is done: it reset the deadlines
            rechecking = false
            restorePriorities(video)
            findPeers() // the error or pause dropped every peer
        }
        val done = handle.fileProgress(TorrentHandle.PIECE_GRANULARITY)
        if (video.index < done.size && done[video.index] >= video.size) {
            stalledSince = -1
            return "" // the whole episode is here: nothing left to get stuck on
        }
        val raw = st.swig()
        val errc = raw.getErrc()
        if (errc.value() != 0) return onError(raw.getError_file(), errc.message())
        val flags = st.flags()
        if (!ownsTorrent) {
            // A download: pausing it and its priorities are the user's call
            if (flags.has(TorrentFlags.PAUSED)) return "the download is paused"
            return checkPeers(st, now)
        }
        if (flags.has(TorrentFlags.AUTO_MANAGED)) handle.unsetFlags(TorrentFlags.AUTO_MANAGED) // (queue pauses)
        if (flags.has(TorrentFlags.PAUSED)) {
            // Nothing pauses a stream on purpose (pausing playback doesn't pause
            // the torrent). Paused, its files were closed and may have changed
            // meanwhile (libtorrent would take the zeros of a file cut short for
            // downloaded data), so check them while resuming
            if (!recheck("it was paused")) handle.resume()
            return "resuming the paused download"
        }
        if (flags.has(TorrentFlags.UPLOAD_MODE)) {
            // Set by libtorrent after a failed disk write (e.g. disk full), and
            // only lifted on its own after minutes. Cheap to retry: keep at it,
            // so it carries on as soon as the disk is writable again
            if (now - lastWriteRetry >= RETRY_EVERY_MS) {
                Log.w(TAG, "Stream $key can't write to the disk, retrying")
                lastWriteRetry = now
                handle.unsetFlags(TorrentFlags.UPLOAD_MODE)
            }
            return "can't write to the disk, retrying"
        }
        if (st.isFinished) {
            // Wants nothing although the episode isn't all here: something reset
            // its priorities, and the seeds left once it counted as finished
            Log.w(TAG, "Stream $key stopped wanting its file, restarting")
            restorePriorities(video)
            findPeers()
            return "restarting the download"
        }
        if (rerequestLaggingPieces(video, st, now)) return "asking again for a slow piece"
        return checkPeers(st, now)
    }

    private fun torrent_flags_t.has(flag: torrent_flags_t): Boolean = and_(flag).non_zero()

    /**
     * Buffering (or a read) stuck on its last piece or two while data comes in
     * fast: libtorrent sometimes lets a deadline piece lag (e.g. its peer
     * left). Ask for those pieces again, first. True if it did.
     */
    private fun rerequestLaggingPieces(video: VideoFile, st: TorrentStatus, now: Long): Boolean {
        val candidates = startPieces(video) + listOf(waitingPiece).filter { it >= 0 }
        val missing = candidates.filterNot { handle.havePiece(it) }.toSet()
        if (missing.isEmpty() || missing != lagging || st.downloadPayloadRate() == 0) {
            lagging = missing
            laggingSince = now
            return false
        }
        if (now - laggingSince < LAGGING_PIECE_GRACE_MS) return false
        Log.w(TAG, "Stream $key: pieces $missing lag, asking again")
        for (piece in missing) {
            handle.resetPieceDeadline(piece)
            handle.setPieceDeadline(piece, 0)
        }
        laggingSince = now
        return true
    }

    /**
     * A torrent error pauses the torrent for good: clear it and recheck (after
     * a disk error, data on disk may be gone).
     */
    private fun onError(errorFile: Int, text: String): String {
        val kind = if (errorFile >= 0) "disk error" else "error"
        val message = "$kind: $text"
        if (recheck(message)) return "$message, recovering"
        return message
    }

    /**
     * Check the downloaded data again and carry on downloading, so what's
     * missing or damaged on disk is downloaded again. False if it can't help:
     * a download's torrent (not ours to touch), or tried too often (at most
     * once per 10 s, 3 times per episode). Called from read threads too.
     */
    private fun recheck(reason: String): Boolean {
        if (!ownsTorrent || closed) return false
        synchronized(stateLock) {
            if (retries >= MAX_RETRIES) return false
            val now = now()
            if (now - lastRetry < RETRY_EVERY_MS) return true // one was just started: give it time
            retries++
            lastRetry = now
            rechecking = true
        }
        Log.w(TAG, "Stream $key: $reason; checking the data again")
        runCatching {
            handle.swig().clear_error()
            handle.forceRecheck()
            handle.unsetFlags(TorrentFlags.AUTO_MANAGED)
            handle.resume()
        }
        return true
    }

    /** Want the episode (and the preloaded one) again, the part being played first. Call with [stateLock] held. */
    private fun restorePriorities(video: VideoFile) {
        if (ownsTorrent) applyFilePriorities(video) // re-sends the deadlines once applied
        resendDeadlines()
    }

    /**
     * Look for peers again when none sent anything for a while: the regular
     * announces are many minutes apart.
     */
    private fun checkPeers(st: TorrentStatus, now: Long): String {
        val downloaded = st.totalPayloadDownload() // restarts at 0 on resume
        val peers = st.numPeers()
        if (peers > 0 && downloaded != lastDownloaded) {
            lastDownloaded = downloaded
            stalledSince = -1
            return ""
        }
        lastDownloaded = downloaded
        if (stalledSince < 0) stalledSince = now
        if (now - stalledSince < STALL_GRACE_MS) return if (peers > 0) "" else "no peers yet"
        if (now - lastReannounce >= REANNOUNCE_EVERY_MS) {
            Log.w(TAG, "Stream $key gets no data, looking for peers again")
            lastReannounce = now
            findPeers()
        }
        return if (peers > 0) "peers send no data, looking for more" else "no peers, looking for more"
    }

    // ── Pieces ───────────────────────────────────────────────────────────────

    /** Pieces covering bytes [offset, offset+length) of [of] (by default the selected file). */
    private fun pieceRange(offset: Long, length: Long, of: VideoFile? = file): IntRange {
        val video = of ?: return IntRange.EMPTY
        val end = minOf(offset + length, video.size) - 1
        if (end < offset) return IntRange.EMPTY
        val ti = torrentInfo()
        val first = ti.mapFile(video.index, offset, 1).piece()
        val last = ti.mapFile(video.index, end, 1).piece()
        return first..last
    }

    /** Give the pieces covering [offset, offset+length) of [video] increasing deadlines. */
    private fun prioritize(offset: Long, length: Long, firstMs: Int = 100, video: VideoFile? = file) {
        if (file == null || closed) return
        runCatching {
            for ((i, piece) in pieceRange(offset, length, video).withIndex()) {
                if (!handle.havePiece(piece)) handle.setPieceDeadline(piece, firstMs + i * 50)
            }
        }
    }

    @Synchronized
    private fun torrentInfo(): TorrentInfo {
        info?.let { return it }
        val live = handle.torrentFile() ?: throw IOException("No metadata yet")
        TorrentEngine.saveMetadata(live, metaFile)
        // handle.torrentFile() doesn't own its data: it points into libtorrent's
        // torrent, which frees it when the torrent is removed (player closed,
        // stream taken over twice). The read threads of the local server and the
        // status loop keep using this object for a moment after that, and native
        // memory used after being freed crashes the whole app (SIGSEGV, which no
        // catch can stop). Keep a copy of our own instead
        val ti = runCatching { TorrentInfo(torrent_info(live.swig())) }.getOrNull() ?: live
        info = ti
        return ti
    }

    /**
     * Top-level name in the save folder (torrent folder or single file).
     * Before an episode is chosen it's the torrent's name (the same thing), so
     * cache trimming never deletes the data of a stream that is still starting.
     */
    override fun cacheEntry(): String? = file?.path?.replace('\\', '/')?.substringBefore('/')
        ?: runCatching { handle.getName() }.getOrNull()?.ifBlank { null }

    /** This torrent's ".parts" file in the save folder (cache trimming must keep it too). */
    fun partFileName(): String = TorrentEngine.partFileName(handle) ?: ".$key.parts"

    // Its folder (or file) and libtorrent's ".<hash>.parts" file next to it
    override fun cacheEntries(): Set<String> = setOfNotNull(cacheEntry(), partFileName())

    /** No URL of its own: the player serves it through LocalStreamServer. */
    override fun streamUrl(video: VideoFile): String? = null

    // ── Shutdown ─────────────────────────────────────────────────────────────

    /** Stop streaming and (unless kept for the stream cache) delete the data. */
    override fun close(deleteFiles: Boolean) {
        if (closed) return
        closed = true
        synchronized(fileLock) { closeFile() }
        if (!ownsTorrent) {
            runCatching { handle.clearPieceDeadlines() }
            return
        }
        engine.remove(handle, deleteFiles)
        if (deleteFiles) metaFile.delete()
    }

    private fun now() = System.nanoTime() / 1_000_000

    companion object {
        const val METADATA_DIR = ".meta"
        private const val TAG = "StreamSession"

        /** A torrent's video files sorted by path: its episodes, in order. */
        fun videoFilesOf(info: TorrentInfo): List<VideoFile> {
            val files = info.files()
            return (0 until files.numFiles())
                .filter { !files.padFileAt(it) && isVideoName(files.fileName(it)) }
                .map { VideoFile(it, files.filePath(it), files.fileSize(it)) }
                .let(::sortEpisodes)
        }
        /**
         * Files (not [video], pad or empty files) that share [video]'s first or
         * last piece: the ones whose data would land in libtorrent's ".parts" file.
         */
        fun boundaryNeighbours(info: TorrentInfo, video: VideoFile): Set<Int> {
            if (video.size <= 0) return emptySet()
            val first = info.mapFile(video.index, 0, 1).piece()
            val last = info.mapFile(video.index, video.size - 1, 1).piece()
            return filesTouching(info, listOf(first, last)) - video.index
        }

        /** Files holding any byte of [pieces] (pad and empty files skipped). */
        fun filesTouching(info: TorrentInfo, pieces: Collection<Int>): Set<Int> {
            val fs = info.files()
            val out = HashSet<Int>()
            for (p in pieces) {
                for (f in fs.fileIndexAtPiece(p)..fs.lastFileIndexAtPiece(p)) {
                    if (!fs.padFileAt(f) && fs.fileSize(f) > 0) out += f
                }
            }
            return out
        }

        private const val MB = 1024L * 1024
        private const val READ_AHEAD = 16 * MB // minimum bytes prioritized after the play position
        const val TAIL_SIZE = 4 * MB // players read the end first (MKV cues, MP4 index)
        private const val POLL_MS = 50L
        private const val DISK_RETRIES = 100 // x POLL_MS: how long a verified piece may lag behind on disk
        private const val DEADLINE_REFRESH_MS = 2000L
        // Preloading the next episode: deadlines this far out, so the playing
        // episode's pieces (100 ms+) always come first
        private const val PREFETCH_DEADLINE_MS = 30_000
        private const val PLAN_VERIFY_MS = 1000L // see applyPiecePlan

        // Stall recovery, as in the desktop app (see checkHealth)
        private const val HEALTH_CHECK_EVERY_MS = 2_000L
        private const val RETRY_EVERY_MS = 10_000L // between attempts to clear a torrent error
        private const val MAX_RETRIES = 3 // per episode; after that the error just stays on screen
        private const val STALL_GRACE_MS = 15_000L // without peers or data before looking for more
        private const val REANNOUNCE_EVERY_MS = 30_000L // between those lookups
        private const val LAGGING_PIECE_GRACE_MS = 15_000L // buffering waits on the same pieces
    }
}

// ── Pure planning helpers (unit-tested in StreamSessionPlanTest) ─────────────

/** Episodes in playing order: by path, ignoring case (no natural number sort). */
internal fun sortEpisodes(files: List<VideoFile>): List<VideoFile> = files.sortedBy { it.path.lowercase() }

/** What [planPriorities] decided: per-file and per-piece priorities, the LOW files, and a probe piece. */
internal class PriorityPlan<P>(
    val files: List<P>,
    val pieces: List<P>,
    /** Files set to LOW (boundary neighbours and files wanted before), every other piece of theirs [ignore]. */
    val kept: Set<Int>,
    /** A piece of a [kept] file left at [ignore] (-1 if none): shows whether libtorrent reset the piece priorities. */
    val probe: Int,
)

/**
 * The priority plan of StreamSession.applyFilePriorities, without libtorrent.
 * [wanted]: file index -> priority, in order (the preloaded episode, then the
 * playing one). Each wanted file's pieces get at least its priority. Files
 * sharing a wanted file's first or last piece ([filesTouching] skips pad and
 * empty files), and those in [everWanted], become [low] with their other
 * pieces [ignore]: no file left at [ignore] holds a byte of a wanted piece, so
 * nothing lands in libtorrent's ".parts" file. [P] is libtorrent's Priority in
 * the app (compared by ordinal).
 */
internal fun <P : Comparable<P>> planPriorities(
    numFiles: Int,
    numPieces: Int,
    wanted: Map<Int, P>,
    everWanted: Set<Int>,
    ignore: P,
    low: P,
    filePieces: (Int) -> IntRange?,
    filesTouching: (List<Int>) -> Set<Int>,
    isPadFile: (Int) -> Boolean,
): PriorityPlan<P> {
    val files = MutableList(numFiles) { ignore }
    val pieces = MutableList(numPieces) { ignore }
    val kept = HashSet<Int>()
    for ((index, priority) in wanted) {
        files[index] = priority
        val range = filePieces(index) ?: continue
        for (p in range) if (pieces[p] < priority) pieces[p] = priority
        kept += filesTouching(listOf(range.first, range.last))
    }
    everWanted.filterTo(kept) { it < numFiles && !isPadFile(it) }
    kept -= wanted.keys
    var probe = -1
    for (index in kept) {
        files[index] = low
        if (probe < 0) filePieces(index)?.firstOrNull { pieces[it] == ignore }?.let { probe = it }
    }
    return PriorityPlan(files, pieces, kept, probe)
}
