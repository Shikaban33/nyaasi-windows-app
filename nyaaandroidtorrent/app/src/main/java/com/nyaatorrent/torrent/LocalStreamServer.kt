package com.nyaatorrent.torrent

import android.net.Uri
import java.io.BufferedInputStream
import java.io.Closeable
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Collections
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import kotlin.concurrent.thread

/**
 * A tiny HTTP server on 127.0.0.1 that serves the selected episode of a
 * [StreamingSession] to VLC (which needs a URL, unlike ExoPlayer that reads the
 * torrent directly). Supports Range requests, so VLC can seek; reads wait
 * for the pieces to download (see [StreamingSession.read]).
 *
 * Only for sessions without a URL of their own ([StreamingSession.streamUrl]
 * null): a download being watched. The library's streams have their own server.
 *
 * Only this device can connect, and every URL carries a random token, so
 * other apps on the phone can't read the stream by guessing the port.
 */
class LocalStreamServer(private val stream: StreamingSession) : Closeable {
    private val socket = ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"))
    private val token = ByteArray(16).also { SecureRandom().nextBytes(it) }
        .joinToString("") { "%02x".format(it) }

    /** The connection being served: a new request (a seek) replaces it. */
    @Volatile private var current: Thread? = null
    /** Guards handing [current] over, so an interrupt only reaches the thread that still owns it. */
    private val readerLock = Any()
    @Volatile private var closed = false
    private val clients: MutableSet<Socket> = Collections.synchronizedSet(HashSet())
    // VLC needs one or two connections at a time: a few threads, no more
    private val workers = Executors.newFixedThreadPool(MAX_CONNECTIONS) { r ->
        Thread(r, "stream-http-client").apply { isDaemon = true }
    }

    init {
        thread(name = "stream-http", isDaemon = true) {
            while (!closed) {
                val client = try {
                    socket.accept()
                } catch (e: Exception) {
                    break // closed (anything thrown here would end the app: uncaught on this thread)
                }
                if (clients.size >= MAX_CONNECTIONS * 2) {
                    runCatching { client.close() } // something is flooding us
                    continue
                }
                clients += client
                try {
                    workers.execute { serve(client) }
                } catch (e: RejectedExecutionException) {
                    clients -= client
                    runCatching { client.close() }
                }
            }
        }
    }

    /** The URL of [video] (it must be the selected file when VLC reads it). */
    fun uri(video: VideoFile): Uri =
        Uri.parse("http://127.0.0.1:${socket.localPort}/$token/${video.index}")

    private fun serve(client: Socket) {
        // Everything is caught: an exception escaping a pool thread is uncaught and
        // ends the whole app (closing the socket in use{} can throw too)
        try {
            serveClient(client)
        } catch (e: Exception) {
            // already handled or harmless: the connection is gone
        } finally {
            // An interrupt aimed at this thread's last request must not hit the next one
            Thread.interrupted()
        }
    }

    private fun serveClient(client: Socket) {
        client.use {
            try {
                // The whole request header must arrive in time, not just each byte
                client.soTimeout = HEADER_TIMEOUT_MS
                // The header goes out in its own small write: without this, Nagle's
                // algorithm can hold it back (each seek is a new connection)
                client.tcpNoDelay = true
                val deadline = System.currentTimeMillis() + HEADER_TIMEOUT_MS
                val input = BufferedInputStream(client.getInputStream())
                val requestLine = readLine(input, deadline) ?: return
                val headers = HashMap<String, String>()
                while (true) {
                    val line = readLine(input, deadline) ?: return
                    if (line.isEmpty()) break
                    if (headers.size >= MAX_HEADERS) return
                    val colon = line.indexOf(':')
                    if (colon > 0) headers[line.substring(0, colon).trim().lowercase()] = line.substring(colon + 1).trim()
                }
                client.soTimeout = 0
                respond(requestLine, headers, client.getOutputStream())
            } catch (e: IOException) {
                // VLC closed the connection (seek, stop) or the stream closed
            } catch (e: RuntimeException) {
                // libtorrent throws on a torrent removed mid-read (player closed, download
                // removed). Uncaught, it would kill this pool thread and with it the app
            } catch (e: OutOfMemoryError) {
                // A read buffer when memory is short: drop this connection, VLC reconnects
            } finally {
                clients -= client
            }
        }
    }

    private fun respond(requestLine: String, headers: Map<String, String>, out: OutputStream) {
        val parts = requestLine.split(' ')
        val method = parts.getOrNull(0)
        val path = parts.getOrNull(1).orEmpty()
        val video = stream.file
        if (method != "GET" && method != "HEAD") return status(out, "405 Method Not Allowed")
        val segments = path.trim('/').split('/')
        val tokenOk = segments.size == 2 &&
            MessageDigest.isEqual(segments[0].toByteArray(), token.toByteArray())
        if (video == null || !tokenOk || segments[1] != video.index.toString()) {
            return status(out, "404 Not Found")
        }

        val size = video.size
        val range = parseByteRange(headers["range"], size)
            ?: return status(out, "416 Range Not Satisfiable", size)
        val start = range.start
        val end = range.end
        val header = responseHeader(range, size, video.name)
        out.write(header.toByteArray(Charsets.US_ASCII))
        out.flush()
        if (method == "HEAD") return

        // One reader at a time: an older connection (before a seek) would keep
        // asking for pieces that aren't needed any more
        // VLC reconnects for every seek (the index at the end of the file, then back),
        // and with --http-reconnect after a cut. Hand over under the lock: a thread
        // that already finished its old request (and may serve another one now)
        // gives up ownership in the same lock, so it can't be interrupted by mistake
        val me = Thread.currentThread()
        synchronized(readerLock) {
            current?.takeIf { it !== me }?.interrupt()
            current = me
        }
        val buffer = ByteArray(CHUNK)
        var position = start
        try {
            while (position <= end && !closed && current === me) {
                val n = stream.read(position, buffer, 0, minOf(CHUNK.toLong(), end - position + 1).toInt())
                if (n <= 0) break
                out.write(buffer, 0, n)
                position += n
            }
            out.flush()
        } catch (e: SocketException) {
            // VLC hung up
        } finally {
            synchronized(readerLock) { if (current === me) current = null }
        }
    }

    private fun status(out: OutputStream, status: String, size: Long? = null) {
        out.write(statusHeader(status, size).toByteArray(Charsets.US_ASCII))
        out.flush()
    }

    /** One CRLF-terminated header line (null at the end of the stream or if too long). */
    private fun readLine(input: InputStream, deadline: Long): String? {
        val sb = StringBuilder()
        while (true) {
            if (System.currentTimeMillis() > deadline) return null
            val c = input.read()
            if (c < 0) return null
            if (c == '\n'.code) return sb.toString().trimEnd('\r')
            if (sb.length >= MAX_LINE) return null
            sb.append(c.toChar())
        }
    }

    override fun close() {
        closed = true
        runCatching { socket.close() }
        synchronized(readerLock) { current?.interrupt() }
        // Unblocks threads stuck writing to a connection that stopped reading
        synchronized(clients) { clients.toList() }.forEach { runCatching { it.close() } }
        workers.shutdownNow()
    }

    private companion object {
        const val CHUNK = 256 * 1024
        const val HEADER_TIMEOUT_MS = 10_000
        const val MAX_LINE = 8 * 1024
        const val MAX_HEADERS = 64
        const val MAX_CONNECTIONS = 4
    }
}

// ── Pure HTTP helpers (unit-tested in LocalStreamServerTest) ─────────────────

private val RANGE_HEADER = Regex("""bytes=(\d*)-(\d*)""")

/** Bytes [start]..[end] (inclusive) to send; [partial] when a Range header asked for them (206). */
internal data class ByteRange(val start: Long, val end: Long, val partial: Boolean)

/**
 * The part of a [size]-byte file a Range header ([range], null when absent)
 * asks for: one "bytes=a-b", "bytes=a-" or "bytes=-n" range. Null when it
 * can't be served (416): malformed, several ranges, or starting past the end.
 */
internal fun parseByteRange(range: String?, size: Long): ByteRange? {
    var start = 0L
    var end = size - 1
    if (range == null) return ByteRange(start, end, partial = false)
    val match = RANGE_HEADER.matchEntire(range) ?: return null
    val (from, to) = match.destructured
    if (from.isEmpty()) {
        // "bytes=-N": the last N bytes
        start = maxOf(0L, size - (to.toLongOrNull() ?: return null))
    } else {
        start = from.toLongOrNull() ?: return null
        if (to.isNotEmpty()) end = minOf(end, to.toLongOrNull() ?: end)
    }
    if (start >= size || start > end) return null
    return ByteRange(start, end, partial = true)
}

/** The response header for sending [range] of the [size]-byte file [fileName]. */
internal fun responseHeader(range: ByteRange, size: Long, fileName: String): String = buildString {
    append(if (range.partial) "HTTP/1.1 206 Partial Content\r\n" else "HTTP/1.1 200 OK\r\n")
    append("Content-Type: ${streamMimeType(fileName)}\r\n")
    append("Accept-Ranges: bytes\r\n")
    append("Content-Length: ${range.end - range.start + 1}\r\n")
    if (range.partial) append("Content-Range: bytes ${range.start}-${range.end}/$size\r\n")
    append("Connection: close\r\n\r\n")
}

/** A body-less response ([size]: the file size, for a 416's Content-Range). */
internal fun statusHeader(status: String, size: Long? = null): String {
    val extra = if (size != null) "Content-Range: bytes */$size\r\n" else ""
    return "HTTP/1.1 $status\r\n${extra}Content-Length: 0\r\nConnection: close\r\n\r\n"
}

internal fun streamMimeType(name: String): String = when (name.substringAfterLast('.').lowercase()) {
    "mkv" -> "video/x-matroska"
    "mp4", "m4v" -> "video/mp4"
    "webm" -> "video/webm"
    "avi" -> "video/x-msvideo"
    "ts" -> "video/mp2t"
    else -> "application/octet-stream"
}
