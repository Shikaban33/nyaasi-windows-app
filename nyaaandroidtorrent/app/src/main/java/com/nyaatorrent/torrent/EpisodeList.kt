package com.nyaatorrent.torrent

import com.nyaatorrent.data.Http
import com.nyaatorrent.data.SearchResult
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Request
import okio.Buffer
import org.libtorrent4j.TorrentInfo
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Lists a torrent's episodes without waiting for peers: Nyaa serves the
 * .torrent file of every upload, and that file already has the file list.
 */
object EpisodeList {
    // Only Nyaa itself (over HTTPS), whatever the result's link says
    private val VIEW_URL = Regex("""^https://(nyaa\.si|sukebei\.nyaa\.si)/view/(\d+)""")
    private const val MAX_TORRENT_BYTES = 10L * 1024 * 1024

    /** "https://nyaa.si/view/123" -> "https://nyaa.si/download/123.torrent" */
    fun torrentUrl(result: SearchResult): String? =
        VIEW_URL.find(result.url.trim())?.let { m ->
            "https://${m.groupValues[1]}/download/${m.groupValues[2]}.torrent"
        }

    /**
     * The result's video files, the same list (and paths) the player gets.
     * The .torrent is also saved to [metaDir], where [GoStreamEngine] looks for
     * metadata, so watching an episode starts without fetching it from peers.
     */
    suspend fun load(result: SearchResult, metaDir: File): List<VideoFile> = withContext(Dispatchers.IO) {
        StreamSession.videoFilesOf(fetchTorrent(result, metaDir))
    }

    /**
     * The result's torrent from Nyaa (or from [metaDir] if saved before). When
     * it matches the magnet link it is saved there for [GoStreamEngine].
     * [quick] gives up after a few seconds (Watch shouldn't wait long: peers
     * can send the file list too). Blocks; throws IOException.
     */
    fun fetchTorrent(result: SearchResult, metaDir: File, quick: Boolean = false): TorrentInfo {
        val file = File(metaDir, "${result.key}.torrent")
        TorrentEngine.loadMetadata(file)?.let { return it }
        val url = torrentUrl(result) ?: throw IOException("This torrent has no Nyaa page to get its episodes from.")
        val client = if (quick) Http.client.newBuilder().callTimeout(QUICK_TIMEOUT_S, TimeUnit.SECONDS).build() else Http.client
        val bytes = client.newCall(Request.Builder().url(url).build()).execute().use { response ->
            if (!response.isSuccessful) throw IOException("Nyaa answered HTTP ${response.code}")
            // Read at most a little over the limit, whatever the server sends
            val buffer = Buffer()
            response.body.source().use { source ->
                while (buffer.size <= MAX_TORRENT_BYTES && source.read(buffer, 64 * 1024) != -1L) Unit
            }
            if (buffer.size > MAX_TORRENT_BYTES) throw IOException("The torrent file is too big.")
            buffer.readByteArray()
        }
        val info = runCatching { TorrentInfo(bytes) }.getOrNull()?.takeIf { it.isValid }
            ?: throw IOException("Nyaa didn't send a valid torrent file.")
        if (info.infoHash().toHex().equals(result.key, ignoreCase = true) && !file.isFile) {
            runCatching {
                metaDir.mkdirs()
                file.writeBytes(bytes)
            }
        }
        return info
    }

    private const val QUICK_TIMEOUT_S = 5L
}
