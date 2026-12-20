package com.nyaatorrent.torrent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** StreamCache's pure helpers: the torrent-engine cache entries and trimming its saved .torrent files. */
class StreamCacheTest {
    private val hash = "0123456789abcdef0123456789abcdef01234567"
    private val day = 24L * 60 * 60 * 1000

    @Test
    fun goCacheEntriesAreInfoHashFolders() {
        assertEquals(hash, goCacheEntryKey("$hash.go"))
        assertEquals(hash, goCacheEntryKey("${hash.uppercase()}.GO"))
        assertNull(goCacheEntryKey("$hash.parts"))
        assertNull(goCacheEntryKey(".$hash.parts"))
        assertNull(goCacheEntryKey("${hash}0.go"))
        assertNull(goCacheEntryKey("[Group] Show - 01.go"))
        assertNull(goCacheEntryKey(".meta"))
        assertNull(goCacheEntryKey(".go"))
    }

    @Test
    fun oldMetadataGoesFirstThenWhatDoesNotFit() {
        val now = 100 * day
        val files = listOf(
            MetadataFile("new.torrent", 10, now - 1 * day),
            MetadataFile("older.torrent", 10, now - 2 * day),
            MetadataFile("oldest.torrent", 10, now - 3 * day),
            MetadataFile("ancient.torrent", 1, now - 61 * day),
        )
        assertEquals(setOf("ancient.torrent"), metadataToDelete(files, now, maxBytes = 1000, maxAgeMs = 60 * day))
        // Only 20 bytes may stay: the two newest
        assertEquals(
            setOf("oldest.torrent", "ancient.torrent"),
            metadataToDelete(files, now, maxBytes = 20, maxAgeMs = 60 * day),
        )
    }

    @Test
    fun metadataOfCachedTorrentsStays() {
        val now = 100 * day
        val files = listOf(
            MetadataFile("$hash.torrent", 50, now - 90 * day),
            MetadataFile("other.torrent", 10, now - 1 * day),
        )
        // Kept whatever its age (keys in any case)
        assertEquals(
            emptySet<String>(),
            metadataToDelete(files, now, maxBytes = 1000, maxAgeMs = 60 * day, keepKeys = setOf(hash.uppercase())),
        )
        // ...and it still counts towards the size (newest first: the older file no longer fits)
        val newerKept = listOf(
            MetadataFile("$hash.torrent", 50, now - 1 * day),
            MetadataFile("other.torrent", 10, now - 2 * day),
        )
        assertEquals(
            setOf("other.torrent"),
            metadataToDelete(newerKept, now, maxBytes = 55, maxAgeMs = 60 * day, keepKeys = setOf(hash)),
        )
        // "Clear cache": nothing but the kept ones
        assertEquals(
            setOf("other.torrent"),
            metadataToDelete(files, now, maxBytes = 0, maxAgeMs = 60 * day, keepKeys = setOf(hash)),
        )
        assertEquals(
            setOf("$hash.torrent", "other.torrent"),
            metadataToDelete(files, now, maxBytes = 0, maxAgeMs = 60 * day),
        )
    }
}
