package com.nyaatorrent.torrent

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec

/**
 * Lets ExoPlayer read the selected video straight from the torrent: reads
 * block until the data is downloaded (see [StreamingSession.read]).
 * No local HTTP server needed.
 *
 * Extractors read a few bytes at a time, so reads go through a buffer that
 * is refilled in big chunks.
 */
class TorrentDataSource(private val stream: StreamingSession) : BaseDataSource(/* isNetwork = */ true) {
    private var uri: Uri? = null
    private var position = 0L
    private var bytesRemaining = 0L
    private var opened = false
    private val buffer = ByteArray(BUFFER_SIZE)
    private var bufferStart = 0L // file position of buffer[0]
    private var bufferLength = 0

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        transferInitializing(dataSpec)
        val video = stream.file ?: throw DataSourceException(PlaybackException.ERROR_CODE_IO_FILE_NOT_FOUND)
        position = dataSpec.position
        if (position > video.size) {
            throw DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
        }
        bytesRemaining = if (dataSpec.length != C.LENGTH_UNSET.toLong()) dataSpec.length
        else video.size - position
        opened = true
        transferStarted(dataSpec)
        return bytesRemaining
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (bytesRemaining == 0L) return C.RESULT_END_OF_INPUT
        if (position < bufferStart || position >= bufferStart + bufferLength) {
            // Refill: as much as is downloaded (up to the end of the piece, with libtorrent)
            val n = stream.read(position, this.buffer, 0, minOf(BUFFER_SIZE.toLong(), bytesRemaining).toInt())
            if (n < 0) return C.RESULT_END_OF_INPUT
            bufferStart = position
            bufferLength = n
        }
        val available = (bufferStart + bufferLength - position).toInt()
        val count = minOf(length.toLong(), bytesRemaining, available.toLong()).toInt()
        System.arraycopy(this.buffer, (position - bufferStart).toInt(), buffer, offset, count)
        position += count
        bytesRemaining -= count
        bytesTransferred(count)
        return count
    }

    override fun getUri(): Uri? = uri

    override fun close() {
        uri = null
        if (opened) {
            opened = false
            transferEnded()
        }
    }

    companion object {
        private const val BUFFER_SIZE = 512 * 1024
    }

    class Factory(private val stream: StreamingSession) : DataSource.Factory {
        override fun createDataSource(): DataSource = TorrentDataSource(stream)
    }
}
