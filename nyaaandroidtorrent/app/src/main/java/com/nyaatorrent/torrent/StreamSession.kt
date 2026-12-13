package com.nyaatorrent.torrent

import com.nyaatorrent.data.isVideoName
import com.nyaatorrent.data.torrentKey
import org.libtorrent4j.Priority
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentInfo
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
 * A port of the desktop app's streaming engine.
 */
class StreamSession(
    private val engine: TorrentEngine,
    val magnet: String,
    val saveDir: File,
    prebufferBytes: Long,
    private val readAheadSeconds: Int,
    /** Use a torrent that is already downloading (never deleted on close). */
    existing: TorrentHandle? = null,
) {
    val key = torrentKey(magnet)
    private val metaFile = File(saveDir, "$METADATA_DIR/$key.torrent")
    private val ownsTorrent = existing == null
    val handle: TorrentHandle = existing
        // Also takes over a warm torrent (see TorrentWarmer): add() returns it
        ?: engine.add(magnet, saveDir, TorrentEngine.loadMetadata(metaFile), dontDownload = true)

    @Volatile var file: VideoFile? = null
        private set
    @Volatile var closed = false
        private set

    private val prebuffer = maxOf(MB, prebufferBytes)
    @Volatile private var readAhead = maxOf(READ_AHEAD, 3 * prebuffer)
    @Volatile private var lastReadEnd = 0L // used to detect seeks
    @Volatile private var startOffset = 0L // where playback starts (resume point)
    @Volatile private var prioritizedPiece = -1 // piece the deadlines were last set from
    @Volatile private var prefetched = -1 // file index of the preloaded next episode
    /** Piece priorities to set once libtorrent applied [select]'s file priorities (see [applyPiecePlan]). */
    @Volatile private var piecePlan: Pair<Array<Priority>, Array<Priority>>? = null
    private var info: TorrentInfo? = null
    private var raf: RandomAccessFile? = null
    private val fileLock = Any()

    // ── Metadata and file selection ──────────────────────────────────────────

    fun hasMetadata(): Boolean = runCatching { handle.status().hasMetadata() }.getOrDefault(false)

    fun name(): String = runCatching { handle.status().name() }.getOrNull()?.ifBlank { null } ?: "Unknown"

    /** Video files sorted by path. Requires metadata. */
    fun videoFiles(): List<VideoFile> =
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
    fun select(video: VideoFile, startFraction: Float = 0f) {
        handle.clearPieceDeadlines() // drop the previous file's urgent pieces
        lastReadEnd = 0
        prioritizedPiece = -1
        prefetched = -1
        synchronized(fileLock) {
            raf?.close()
            raf = null
        }
        val ti = torrentInfo()
        val numFiles = ti.numFiles()
        val wasFinished = isFinished()
        if (ownsTorrent) {
            val priorities = Priority.array(Priority.IGNORE, numFiles)
            // Files sharing the episode's first or last piece get LOW, not IGNORE.
            // libtorrent keeps the data of IGNORE files in its ".parts" file and
            // copies it out when the file is wanted later. A boundary piece that's
            // only half done then fails that copy (file_too_short): libtorrent sets
            // an error and pauses the torrent, which never gets peers again (picking
            // the next episode, or prefetch() wanting it). Their other pieces are
            // set to IGNORE below, so they still don't download
            val neighbours = boundaryNeighbours(ti, video)
            neighbours.forEach { priorities[it] = Priority.LOW }
            priorities[video.index] = Priority.TOP_PRIORITY
            handle.prioritizeFiles(priorities)
            piecePlan = if (neighbours.isEmpty()) {
                null
            } else {
                val pieces = Priority.array(Priority.IGNORE, ti.numPieces())
                for (p in pieceRange(0, video.size, video)) pieces[p] = Priority.TOP_PRIORITY
                priorities to pieces
            }
            applyPiecePlan()
        } else {
            handle.filePriority(video.index, Priority.TOP_PRIORITY)
        }
        if (wasFinished) findPeers()
        file = video
        // Back off a little: the resume estimate (time / duration) is rough
        val estimate = (video.size * startFraction.coerceIn(0f, 1f)).toLong()
        startOffset = maxOf(0L, estimate - prebuffer / 2)
        prioritize(maxOf(0L, video.size - TAIL_SIZE), TAIL_SIZE, firstMs = 0)
        prioritize(0, maxOf(prebuffer, readAhead))
        if (startOffset > 0) prioritize(startOffset, prebuffer)
    }

    /**
     * Set the piece priorities [select] planned. libtorrent resets every piece
     * priority when new file priorities take effect (after a disk job, a moment
     * later), so this waits until the torrent reports those file priorities.
     * Called again from [bufferStatus] (every second while the player is open).
     */
    private fun applyPiecePlan() {
        val (files, pieces) = piecePlan ?: return
        runCatching {
            if (handle.filePriorities().contentEquals(files)) {
                handle.prioritizePieces(pieces)
                piecePlan = null
                prioritizedPiece = -1 // deadlines are sent again on the next read
            }
        }
    }

    /** Nothing left to download (no file wanted yet, or the wanted ones are done). */
    private fun isFinished(): Boolean = runCatching { handle.status().isFinished }.getOrDefault(false)

    /**
     * Ask trackers and the DHT for peers now. Needed after a finished torrent
     * wants data again: while finished it didn't connect to seeds, and the
     * next regular announce can be half an hour away.
     */
    private fun findPeers() {
        runCatching {
            handle.forceReannounce()
            handle.forceDHTAnnounce()
        }
    }

    // ── Reading ──────────────────────────────────────────────────────────────

    /**
     * Read up to [length] bytes at [position] into [buffer], waiting for them
     * to download. Returns the count (never past the end of the current
     * piece) or -1 at the end of the file.
     */
    fun read(position: Long, buffer: ByteArray, offset: Int, length: Int): Int {
        val video = file ?: throw IOException("No file selected")
        var count = minOf(length.toLong(), video.size - position).toInt()
        if (count <= 0) return -1
        val ti = torrentInfo()
        val request = ti.mapFile(video.index, position, 1)
        val piece = request.piece()
        count = minOf(count, ti.pieceSize(piece) - request.start())

        if (position !in lastReadEnd..lastReadEnd + readAhead) {
            // The player jumped (seek, or reading the file's index): drop the old
            // deadlines so they don't compete with what is needed now
            handle.clearPieceDeadlines()
            prioritizedPiece = -1
            prefetched = -1 // its deadlines went too: send them again
        }
        // Deadlines only need refreshing when playback reaches a new piece:
        // doing it on every (often tiny) read made reading crawl
        if (piece != prioritizedPiece) {
            prioritize(position, readAhead)
            prioritizedPiece = piece
        }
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
        val read = readFromDisk(video, position, buffer, offset, count)
        lastReadEnd = position + read
        return read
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

    private fun readFromDisk(video: VideoFile, position: Long, buffer: ByteArray, offset: Int, count: Int): Int {
        // The piece is verified, but the file write can lag a moment behind
        repeat(100) {
            if (closed) throw StreamClosedException()
            val n = synchronized(fileLock) {
                runCatching {
                    val f = raf ?: RandomAccessFile(File(saveDir, video.path), "r").also { raf = it }
                    f.seek(position)
                    f.read(buffer, offset, count)
                }.getOrDefault(-1)
            }
            if (n == count) return n
            pause()
        }
        throw IOException("Could not read ${video.name} at $position")
    }

    /**
     * Preload what [video] (the next episode) needs before it can play: its
     * start and end. Low priority with late deadlines, so the playing episode
     * keeps coming first. Switching to it then starts at once.
     */
    fun prefetch(video: VideoFile) {
        val current = file ?: return
        if (closed || video.index == current.index || prefetched == video.index) return
        // select()'s piece priorities aren't set yet: they would undo this one
        if (piecePlan != null) return
        prefetched = video.index
        runCatching {
            val wasFinished = isFinished()
            // A running download fetches every file anyway: only add deadlines
            if (ownsTorrent) {
                handle.filePriority(video.index, Priority.LOW)
                // A neighbour of the playing episode is LOW already, with its pieces
                // at IGNORE (see select()): want the preloaded ones. A piece shared
                // with the playing episode keeps its TOP priority
                val playing = pieceRange(0, current.size, current)
                (pieceRange(0, prebuffer, video) + pieceRange(maxOf(0L, video.size - TAIL_SIZE), TAIL_SIZE, video))
                    .filter { it !in playing }
                    .forEach { handle.piecePriority(it, Priority.LOW) }
            }
            if (wasFinished) findPeers()
            prioritize(0, prebuffer, PREFETCH_DEADLINE_MS, video)
            prioritize(maxOf(0L, video.size - TAIL_SIZE), TAIL_SIZE, PREFETCH_DEADLINE_MS, video)
        }
    }

    /** Turn the read-ahead time into bytes using the episode's bitrate. */
    fun setDuration(durationMs: Long) {
        val video = file ?: return
        if (durationMs <= 0) return
        val bytesPerSecond = video.size / (durationMs / 1000.0)
        readAhead = maxOf(READ_AHEAD, 3 * prebuffer, (bytesPerSecond * readAheadSeconds).toLong())
    }

    /**
     * Progress on what the player needs before starting: the beginning of the
     * file (or the resume point) plus its end, where the index usually is.
     * Counts partly downloaded pieces too: pieces can be 16 MB.
     */
    fun bufferStatus(): BufferStatus {
        if (!closed) applyPiecePlan()
        val st = runCatching { handle.status() }.getOrNull() ?: return BufferStatus()
        val video = file
        if (video == null || !st.hasMetadata()) {
            return BufferStatus(peers = st.numPeers(), seeds = st.numSeeds(), speedBytes = st.downloadRate().toLong())
        }
        val ti = torrentInfo()
        val pieces = (pieceRange(0, prebuffer) + pieceRange(startOffset, prebuffer) +
            pieceRange(maxOf(0, video.size - TAIL_SIZE), TAIL_SIZE)).toSet()
        val needed = pieces.sumOf { ti.pieceSize(it).toLong() }
        val missing = pieces.filterNot { havePiece(it) }.toSet()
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
        )
    }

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
    fun cacheEntry(): String? = file?.path?.replace('\\', '/')?.substringBefore('/')
        ?: runCatching { handle.status().name() }.getOrNull()?.ifBlank { null }

    /** This torrent's ".parts" file in the save folder (cache trimming must keep it too). */
    fun partFileName(): String = TorrentEngine.partFileName(handle) ?: ".$key.parts"

    // ── Shutdown ─────────────────────────────────────────────────────────────

    /** Stop streaming and (unless kept for the stream cache) delete the data. */
    fun close(deleteFiles: Boolean) {
        if (closed) return
        closed = true
        synchronized(fileLock) {
            runCatching { raf?.close() }
            raf = null
        }
        if (!ownsTorrent) {
            runCatching { handle.clearPieceDeadlines() }
            return
        }
        engine.remove(handle, deleteFiles)
        if (deleteFiles) metaFile.delete()
    }

    companion object {
        const val METADATA_DIR = ".meta"

        /** A torrent's video files sorted by path: its episodes, in order. */
        fun videoFilesOf(info: TorrentInfo): List<VideoFile> {
            val files = info.files()
            return (0 until files.numFiles())
                .filter { !files.padFileAt(it) && isVideoName(files.fileName(it)) }
                .map { VideoFile(it, files.filePath(it), files.fileSize(it)) }
                .sortedBy { it.path.lowercase() }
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
        private const val DEADLINE_REFRESH_MS = 2000L
        // Preloading the next episode: deadlines this far out, so the playing
        // episode's pieces (100 ms+) always come first
        private const val PREFETCH_DEADLINE_MS = 30_000
    }
}
