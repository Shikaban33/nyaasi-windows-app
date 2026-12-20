package com.nyaatorrent.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * NyaaClient.toResult: one RSS item's fields (tag -> text) as a SearchResult.
 * The XML walk itself (NyaaClient.parse) uses android.util.Xml, which doesn't
 * work in JVM tests, so the fields are given as the map parse() builds.
 */
class NyaaClientTest {
    private val hash = "abcdef0123456789abcdef0123456789abcdef01"

    private fun item(vararg extra: Pair<String, String>) = mapOf(
        "title" to " [SubsPlease] Show - 01 (1080p) ",
        "nyaa:infoHash" to hash,
        "pubDate" to "Sun, 13 Dec 2026 12:00:00 -0000",
        "nyaa:category" to "Anime - English-translated",
        "nyaa:size" to "1.4 GiB",
        "nyaa:seeders" to "120",
        "nyaa:leechers" to "4",
        "nyaa:downloads" to "3000",
        "guid" to "https://nyaa.si/view/123",
        "nyaa:trusted" to "Yes",
        "nyaa:remake" to "No",
    ) + extra

    @Test
    fun fullItem() {
        val r = NyaaClient.toResult(item())!!
        assertEquals("[SubsPlease] Show - 01 (1080p)", r.name)
        assertEquals("Anime - English-translated", r.category)
        assertEquals("1.4 GiB", r.size)
        assertEquals(120, r.seeders)
        assertEquals(4, r.leechers)
        assertEquals(3000, r.downloads)
        // Noon UTC: the same calendar day in every time zone the tests run in
        assertEquals("2026-12-13", r.date)
        assertEquals("https://nyaa.si/view/123", r.url)
        assertTrue(r.trusted)
        assertFalse(r.remake)
        assertEquals(hash, r.key)
        assertTrue(r.magnet.startsWith("magnet:?xt=urn:btih:$hash&dn="))
    }

    @Test
    fun badNumbersAndDatesDontDropTheItem() {
        val r = NyaaClient.toResult(item("nyaa:seeders" to "n/a", "pubDate" to "yesterday"))!!
        assertEquals(0, r.seeders)
        assertEquals("yesterday", r.date)
    }

    @Test
    fun itemWithoutTitleOrHashIsSkipped() {
        assertNull(NyaaClient.toResult(item("title" to "  ")))
        assertNull(NyaaClient.toResult(item("nyaa:infoHash" to "")))
        assertNull(NyaaClient.toResult(mapOf("title" to "x")))
    }

    @Test
    fun missingOptionalFieldsGiveDefaults() {
        val r = NyaaClient.toResult(mapOf("title" to "x", "nyaa:infoHash" to hash))!!
        assertEquals("", r.category)
        assertEquals("", r.date)
        assertEquals("", r.url)
        assertEquals(0, r.downloads)
        assertFalse(r.trusted)
        assertFalse(r.remake)
    }
}
