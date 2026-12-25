package com.nyaatorrent.data

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.Locale

/** Pure helpers in Models.kt and Library.kt: episode labels, magnets, categories, formatting. */
class ModelsTest {
    private lateinit var savedLocale: Locale

    // formatBytes uses "%.2f": the decimal separator follows the default locale
    // (a comma in e.g. Lithuanian). Pin it so the tests run the same everywhere
    @Before
    fun pinLocale() {
        savedLocale = Locale.getDefault()
        Locale.setDefault(Locale.US)
    }

    @After
    fun restoreLocale() {
        Locale.setDefault(savedLocale)
    }

    // ── episodeLabel ─────────────────────────────────────────────────────────

    @Test
    fun episodeLabelDropsGroupTagsAndExtension() {
        assertEquals("Show - 03", episodeLabel("[Erai-raws] Show - 03 [1080p][ABCD1234].mkv"))
    }

    @Test
    fun episodeLabelDropsFolders() {
        assertEquals("Ep - 01", episodeLabel("Folder/Sub/[A] Ep - 01.mkv"))
        assertEquals("Ep - 01", episodeLabel("Folder\\Sub\\[A] Ep - 01.mkv"))
    }

    @Test
    fun episodeLabelDropsTechnicalParensButKeepsOthers() {
        assertEquals("Show - 01", episodeLabel("[Group] Show (BD 1080p x265) - 01.mkv"))
        assertEquals("Show (2024) - 01", episodeLabel("Show (2024) - 01.mkv"))
    }

    @Test
    fun episodeLabelOfDottedAndUnderscoredNames() {
        assertEquals("Show Name S01E02 1080p", episodeLabel("Show.Name.S01E02.1080p.mkv"))
        assertEquals("Show Name - 05", episodeLabel("Show_Name_-_05.mkv"))
    }

    @Test
    fun episodeLabelFallsBackToTheStem() {
        assertEquals("[Group][1080p]", episodeLabel("[Group][1080p].mkv"))
        assertEquals("Episode 01", episodeLabel("Episode 01"))
    }

    // ── File names ───────────────────────────────────────────────────────────

    @Test
    fun videoNames() {
        assertTrue(isVideoName("a.mkv"))
        assertTrue(isVideoName("A.MKV"))
        assertTrue(isVideoName("x.y.mp4"))
        assertFalse(isVideoName("a.srt"))
        assertFalse(isVideoName("a.ass"))
        assertFalse(isVideoName("mkv")) // no extension
        assertFalse(isVideoName(""))
    }

    // ── Magnets and torrent keys ─────────────────────────────────────────────

    private val hex = "abcdef0123456789abcdef0123456789abcdef01"

    @Test
    fun torrentKeyIsTheLowercasedInfoHash() {
        assertEquals(hex, torrentKey("magnet:?xt=urn:btih:${hex.uppercase()}&dn=Show"))
        val v2 = "0123456789abcdef".repeat(4)
        assertEquals(v2, torrentKey("magnet:?xt=urn:btih:$v2"))
    }

    @Test
    fun base32MagnetGetsTheSameKeyAsItsHexForm() {
        // release-picker's infoHashOf: the key libtorrent and the torrent-engine use (cache folder, metadata)
        val base32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
        val asHex = "00443214c74254b635cf84653a56d7c675be77df"
        assertEquals(asHex, torrentKey("magnet:?xt=urn:btih:$base32&dn=Show"))
        assertEquals(asHex, torrentKey("magnet:?xt=urn:btih:$asHex"))
    }

    @Test
    fun searchResultKeyIsWorkedOutOnceAndNotSerialized() {
        val result = SearchResult(name = "n", magnet = "magnet:?xt=urn:btih:$hex")
        assertEquals(hex, result.key)
        assertTrue(result.key === result.key)
        val json = kotlinx.serialization.json.Json.encodeToString(SearchResult.serializer(), result)
        assertFalse("\"key\"" in json)
        assertEquals(result, kotlinx.serialization.json.Json.decodeFromString(SearchResult.serializer(), json))
    }

    @Test
    fun malformedMagnetGetsAStableHash() {
        val key = torrentKey("magnet:?xt=urn:btih:../../etc&dn=x")
        assertEquals(40, key.length)
        assertTrue(key.all { it in '0'..'9' || it in 'a'..'f' })
        assertEquals(key, torrentKey("magnet:?xt=urn:btih:../../etc&dn=x"))
        assertNotEquals(key, torrentKey("something else"))
    }

    @Test
    fun builtMagnetCarriesHashNameAndTrackers() {
        val magnet = buildMagnet(hex, "A B&C")
        assertTrue(magnet.startsWith("magnet:?xt=urn:btih:$hex&dn=A+B%26C"))
        assertEquals(EXTRA_TRACKERS.size, magnet.split("&tr=").size - 1)
        assertEquals(hex, torrentKey(magnet))
        assertEquals(hex, SearchResult(name = "n", magnet = magnet).key)
    }

    // ── Categories ───────────────────────────────────────────────────────────

    @Test
    fun categoryCodes() {
        assertEquals("1_2", Categories.code("Anime", "English-translated"))
        assertEquals("1_0", Categories.code("Anime", Categories.ALL_SUBCATEGORIES))
        assertEquals("0_0", Categories.code("All categories", "All"))
        assertEquals("0_0", Categories.code("Nope", "Nope"))
        assertEquals("6_2", Categories.code("Software", "Games"))
    }

    @Test
    fun subcategoryNamesStartWithAll() {
        assertEquals(
            listOf("All", "Anime Music Video", "English-translated", "Non-English-translated", "Raw"),
            Categories.subcategoryNames("Anime"),
        )
        assertEquals(listOf("All"), Categories.subcategoryNames("All categories"))
        assertEquals(listOf("All"), Categories.subcategoryNames("Nope"))
    }

    // ── Formatting (Library.kt) ──────────────────────────────────────────────

    @Test
    fun formatBytesUnits() {
        assertEquals("0 B", formatBytes(0))
        assertEquals("1023 B", formatBytes(1023))
        assertEquals("1 KB", formatBytes(1024))
        assertEquals("10 KB", formatBytes(10 * 1024))
        assertEquals("1.0 MB", formatBytes(1L shl 20))
        assertEquals("1.5 MB", formatBytes(3L shl 19))
        assertEquals("1.00 GB", formatBytes(1L shl 30))
        assertEquals("1.50 GB", formatBytes(3L shl 29))
        assertEquals("1024.00 GB", formatBytes(1L shl 40))
    }

    @Test
    fun formatTimes() {
        assertEquals("0:00", formatTime(0))
        assertEquals("0:00", formatTime(-5_000))
        assertEquals("0:59", formatTime(59_999))
        assertEquals("1:05", formatTime(65_000))
        assertEquals("1:02:05", formatTime(3_725_000))
    }

    @Test
    fun watchProgressCountsTheCreditsAsWatched() {
        fun p(pos: Long, dur: Long) = WatchProgress("k", "t", "e", "e", pos, dur, updatedAt = 0)
        val dur = 24 * 60_000L // 90 s before the end counts as watched
        assertFalse(p(dur - 90_001, dur).isFinished)
        assertTrue(p(dur - 90_000, dur).isFinished)
        val movie = 3 * 3600_000L // 5% before the end (9 min) for long files
        assertFalse(p(movie - 540_001, movie).isFinished)
        assertTrue(p(movie - 540_000, movie).isFinished)
        assertFalse(p(0, 0).isFinished) // unknown duration
    }
}
