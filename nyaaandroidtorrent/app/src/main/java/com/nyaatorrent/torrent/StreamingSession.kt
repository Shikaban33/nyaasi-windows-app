package com.nyaatorrent.torrent

/**
 * One torrent being streamed, as the player sees it (PlaybackSource,
 * TorrentDataSource, LocalStreamServer, PlayerController, AppViewModel).
 *
 * Two implementations:
 * - [GoStreamSession]: new streams and warm-ups, through the shared
 *   `torrent-engine` library (anacrolix/torrent, see GoStreamEngine.kt);
 * - [StreamSession]: watching a download in progress, on the download's own
 *   libtorrent torrent (its priorities, pauses and files stay the download's).
 *
 * Calls that touch the engine (everything but the properties) run off the
 * main thread.
 */
interface StreamingSession {
    /** The torrent's key (data.torrentKey), also the watch-progress key. */
    val key: String
    val magnet: String
    val closed: Boolean
    /** The file being streamed (null before [select]). */
    val file: VideoFile?
    /** True when the data lives in the stream cache (StreamCache prunes it); false for a download's folder. */
    val inStreamCache: Boolean

    fun hasMetadata(): Boolean

    /** The torrent's name ("Unknown" without one). */
    fun name(): String

    /** Video files, in episode order. Needs metadata. */
    fun videoFiles(): List<VideoFile>

    /**
     * Start streaming [video] (or switch to it). [startFraction] (0-1) is
     * roughly where playback will start (resuming): that part is fetched
     * before playback too.
     */
    fun select(video: VideoFile, startFraction: Float)

    /** Fetch the start and end of [video] (the next episode) behind the playing one. Cheap to repeat. */
    fun prefetch(video: VideoFile)

    /**
     * The player learned [video]'s duration: the read-ahead follows the
     * bitrate. Ignored unless [video] (compared by index) is still the selected
     * file, checked under the same lock as [select]: a late duration of the
     * previous episode never lands on the next one.
     */
    fun setDuration(video: VideoFile, durationMs: Long)

    /**
     * The player is (or no longer is) buffering while it should play: a hint
     * for the stall watchdog when the player doesn't read through [read] (VLC
     * on the library's URL). No engine call: any thread.
     */
    fun setPlayerWaiting(waiting: Boolean) {}

    /** Progress on what the player needs before starting, and the torrent's stats. Runs [checkHealth] too. */
    fun bufferStatus(): BufferStatus

    /** The stall watchdog (rate-limits itself): why the stream is stuck, "" when fine. */
    fun checkHealth(): String

    /**
     * Read up to [length] bytes of [file] at [position], waiting for them to
     * download. Returns the count (at least 1) or -1 at the end of the file.
     * A thread interrupt ends the wait (InterruptedIOException); a closed
     * session throws [StreamClosedException].
     */
    fun read(position: Long, buffer: ByteArray, offset: Int, length: Int): Int

    /**
     * Top-level name of the torrent's data in its save folder (marked used when
     * the player closes). No engine call: safe on the main thread.
     */
    fun cacheEntry(): String?

    /** Names in the save folder that cache trimming must keep while this session lives. */
    fun cacheEntries(): Set<String>

    /**
     * A ready-made URL VLC (or another app) can stream [video] from, already
     * fully percent-encoded; null when the player must serve it itself
     * (LocalStreamServer). Blocking: off the main thread, after [select].
     */
    fun streamUrl(video: VideoFile): String?

    /** Stop; delete the data when [deleteFiles] (stream cache off). */
    fun close(deleteFiles: Boolean)
}
