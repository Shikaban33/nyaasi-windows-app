package com.nyaatorrent.torrent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Range parsing and response headers of the VLC stream server (LocalStreamServer.kt). */
class LocalStreamServerTest {
    private val size = 1000L

    @Test
    fun noRangeHeaderServesTheWholeFile() {
        assertEquals(ByteRange(0, 999, partial = false), parseByteRange(null, size))
    }

    @Test
    fun closedRange() {
        assertEquals(ByteRange(0, 499, partial = true), parseByteRange("bytes=0-499", size))
        assertEquals(ByteRange(10, 10, partial = true), parseByteRange("bytes=10-10", size))
    }

    @Test
    fun openEndedRangeGoesToTheLastByte() {
        assertEquals(ByteRange(500, 999, partial = true), parseByteRange("bytes=500-", size))
        assertEquals(ByteRange(0, 999, partial = true), parseByteRange("bytes=0-", size))
    }

    @Test
    fun suffixRangeIsTheLastNBytes() {
        assertEquals(ByteRange(800, 999, partial = true), parseByteRange("bytes=-200", size))
    }

    @Test
    fun suffixLongerThanTheFileIsTheWholeFile() {
        assertEquals(ByteRange(0, 999, partial = true), parseByteRange("bytes=-5000", size))
    }

    @Test
    fun endPastEofIsClamped() {
        assertEquals(ByteRange(900, 999, partial = true), parseByteRange("bytes=900-5000", size))
    }

    @Test
    fun endTooBigForALongIsClampedToo() {
        assertEquals(ByteRange(0, 999, partial = true), parseByteRange("bytes=0-99999999999999999999", size))
    }

    @Test
    fun startAtOrPastEofIs416() {
        assertNull(parseByteRange("bytes=1000-", size))
        assertNull(parseByteRange("bytes=1000-1001", size))
        assertNull(parseByteRange("bytes=5000-6000", size))
        assertNull(parseByteRange("bytes=99999999999999999999-", size))
    }

    @Test
    fun invertedRangeIs416() {
        assertNull(parseByteRange("bytes=500-400", size))
    }

    @Test
    fun multiRangeIs416() {
        assertNull(parseByteRange("bytes=0-1,5-6", size))
        assertNull(parseByteRange("bytes=0-1, 5-6", size))
    }

    @Test
    fun malformedIs416() {
        assertNull(parseByteRange("bytes=-", size))
        assertNull(parseByteRange("bytes=-0", size)) // zero-length suffix
        assertNull(parseByteRange("items=0-1", size))
        assertNull(parseByteRange("bytes=abc", size))
        assertNull(parseByteRange("", size))
    }

    @Test
    fun emptyFile() {
        // No Range: a 200 with Content-Length 0
        assertEquals(ByteRange(0, -1, partial = false), parseByteRange(null, 0))
        assertNull(parseByteRange("bytes=0-", 0))
        assertEquals(ByteRange(0, 0, partial = true), parseByteRange("bytes=0-", 1))
    }

    @Test
    fun partialResponseHeader() {
        val header = responseHeader(ByteRange(0, 499, partial = true), size, "[Group] Show - 01.mkv")
        assertEquals(
            "HTTP/1.1 206 Partial Content\r\n" +
                "Content-Type: video/x-matroska\r\n" +
                "Accept-Ranges: bytes\r\n" +
                "Content-Length: 500\r\n" +
                "Content-Range: bytes 0-499/1000\r\n" +
                "Connection: close\r\n\r\n",
            header,
        )
    }

    @Test
    fun fullResponseHeaderHasNoContentRange() {
        val header = responseHeader(ByteRange(0, 999, partial = false), size, "a.mp4")
        assertEquals(
            "HTTP/1.1 200 OK\r\n" +
                "Content-Type: video/mp4\r\n" +
                "Accept-Ranges: bytes\r\n" +
                "Content-Length: 1000\r\n" +
                "Connection: close\r\n\r\n",
            header,
        )
    }

    @Test
    fun statusHeaders() {
        assertEquals(
            "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */1000\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            statusHeader("416 Range Not Satisfiable", 1000),
        )
        assertEquals(
            "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            statusHeader("404 Not Found"),
        )
    }

    @Test
    fun mimeTypes() {
        assertEquals("video/x-matroska", streamMimeType("a.MKV"))
        assertEquals("video/mp4", streamMimeType("a.mp4"))
        assertEquals("video/mp4", streamMimeType("a.m4v"))
        assertEquals("video/webm", streamMimeType("a.webm"))
        assertEquals("video/x-msvideo", streamMimeType("a.avi"))
        assertEquals("video/mp2t", streamMimeType("a.ts"))
        assertEquals("application/octet-stream", streamMimeType("a.wmv"))
        assertEquals("application/octet-stream", streamMimeType("noextension"))
    }
}
