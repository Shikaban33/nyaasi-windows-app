package com.nyaatorrent.player

import android.content.Context
import android.net.Uri
import androidx.media3.common.MediaItem
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import com.nyaatorrent.data.isVideoName
import com.nyaatorrent.torrent.BufferStatus
import com.nyaatorrent.torrent.LocalStreamServer
import com.nyaatorrent.torrent.StreamingSession
import com.nyaatorrent.torrent.TorrentDataSource
import com.nyaatorrent.torrent.VideoFile
import com.nyaatorrent.torrent.orderEpisodes
import kotlinx.coroutines.delay
import java.io.File

/** Something the player can play episodes from: a torrent or a downloaded folder. */
sealed interface PlaybackSource {
    val key: String
    val title: String

    /** Waits until the list of episodes is known (torrent metadata). */
    suspend fun awaitReady(onStatus: (BufferStatus) -> Unit)
    fun videoFiles(): List<VideoFile>
    fun select(video: VideoFile, startFraction: Float)
    fun bufferStatus(): BufferStatus
    fun mediaSource(context: Context, video: VideoFile): MediaSource
    /** A URL for [video] that VLC can open (after [select]). */
    fun streamUri(video: VideoFile): Uri
    /** [video]'s duration, ignored if another episode is selected by now. */
    fun setDuration(video: VideoFile, durationMs: Long) {}
    /** Start downloading [video] (the next episode) in the background. */
    fun prefetch(video: VideoFile) {}
    fun close(keepFiles: Boolean)
}

/**
 * A torrent being streamed: through the torrent-engine library
 * (GoStreamSession), or a download being watched (StreamSession).
 */
class TorrentSource(val stream: StreamingSession, override val title: String) : PlaybackSource {
    override val key: String get() = stream.key

    override suspend fun awaitReady(onStatus: (BufferStatus) -> Unit) {
        while (!stream.hasMetadata()) {
            if (stream.closed) return
            onStatus(stream.bufferStatus())
            delay(250)
        }
    }

    override fun videoFiles() = stream.videoFiles()
    override fun select(video: VideoFile, startFraction: Float) = stream.select(video, startFraction)
    override fun bufferStatus() = stream.bufferStatus()
    override fun setDuration(video: VideoFile, durationMs: Long) = stream.setDuration(video, durationMs)
    override fun prefetch(video: VideoFile) = stream.prefetch(video)

    override fun mediaSource(context: Context, video: VideoFile): MediaSource =
        ProgressiveMediaSource.Factory(TorrentDataSource.Factory(stream))
            .createMediaSource(MediaItem.fromUri("torrent://${stream.key}/${video.index}"))

    private var server: LocalStreamServer? = null

    /** The library's URL (already fully encoded: pass it as it is), or our own server's. */
    @Synchronized
    override fun streamUri(video: VideoFile): Uri =
        stream.streamUrl(video)?.let { Uri.parse(it) }
            ?: (server ?: LocalStreamServer(stream).also { server = it }).uri(video)

    override fun close(keepFiles: Boolean) {
        synchronized(this) { server?.close() }
        stream.close(deleteFiles = !keepFiles)
    }
}

/** A downloaded file, or a folder of episodes. Never deletes anything. */
class LocalSource(private val root: File) : PlaybackSource {
    override val key: String = "file:" + root.absolutePath
    override val title: String = root.name
    private val files: List<File> by lazy {
        val all = if (root.isDirectory) root.walkTopDown().filter { it.isFile }.toList() else listOf(root)
        val videos = all.filter { isVideoName(it.name) }
        // The same episode order as a torrent's (samples and extras folders left out)
        val base = root.parentFile ?: root
        orderEpisodes(videos.mapIndexed { i, f -> VideoFile(i, f.relativeToOrSelf(base).path, f.length()) })
            .map { videos[it.index] }
    }

    override suspend fun awaitReady(onStatus: (BufferStatus) -> Unit) {}

    override fun videoFiles(): List<VideoFile> = files.mapIndexed { i, f ->
        VideoFile(i, f.relativeToOrSelf(root.parentFile ?: root).path, f.length())
    }

    override fun select(video: VideoFile, startFraction: Float) {}

    override fun bufferStatus() = BufferStatus(ready = true, downloadedPercent = 100f)

    override fun mediaSource(context: Context, video: VideoFile): MediaSource =
        ProgressiveMediaSource.Factory(DefaultDataSource.Factory(context))
            .createMediaSource(MediaItem.fromUri(Uri.fromFile(files[video.index])))

    override fun streamUri(video: VideoFile): Uri = Uri.fromFile(files[video.index])

    override fun close(keepFiles: Boolean) {}
}
