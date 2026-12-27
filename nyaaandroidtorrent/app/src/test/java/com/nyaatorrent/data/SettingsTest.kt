package com.nyaatorrent.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Settings.kt: parsing saved prefs with fallbacks, saving, search history, option lists. */
class SettingsTest {
    /** SharedPreferences stand-in: a map, readable and writable like the real thing. */
    private class FakePrefs(vararg initial: Pair<String, Any>) : SettingsReader, SettingsWriter {
        val values = HashMap<String, Any>(initial.toMap())
        override fun getBoolean(key: String, defaultValue: Boolean): Boolean = values[key] as? Boolean ?: defaultValue
        override fun getInt(key: String, defaultValue: Int): Int = values[key] as? Int ?: defaultValue
        override fun getString(key: String, defaultValue: String?): String? = values[key] as? String ?: defaultValue
        override fun putBoolean(key: String, value: Boolean) {
            values[key] = value
        }
        override fun putInt(key: String, value: Int) {
            values[key] = value
        }
        override fun putString(key: String, value: String) {
            values[key] = value
        }
    }

    private fun parse(vararg prefs: Pair<String, Any>) = parseSettings(FakePrefs(*prefs))

    @Test
    fun nothingSavedGivesTheDefaults() {
        assertEquals(AppSettings(), parse())
    }

    @Test
    fun defaultsAreOfferedOptions() {
        val d = AppSettings()
        assertTrue(d.uiScale in UI_SCALE_OPTIONS)
        assertTrue(d.audioLanguage in AUDIO_OPTIONS)
        assertTrue(d.subtitleLanguage in SUBTITLE_OPTIONS)
        assertTrue(d.playerEngine in PLAYER_ENGINES)
        assertTrue(d.bufferMb in BUFFER_OPTIONS_MB)
        assertTrue(d.readAheadSeconds in READ_AHEAD_OPTIONS.values)
        assertTrue(d.cacheGb in CACHE_OPTIONS_GB)
        assertTrue(d.maxDownloads in 1..10)
        assertTrue(d.category in Categories.all)
        assertTrue(d.subcategory in Categories.subcategoryNames(d.category))
    }

    @Test
    fun maxDownloadsIsClampedTo1To10() {
        assertEquals(1, parse("max_downloads" to 0).maxDownloads)
        assertEquals(1, parse("max_downloads" to -3).maxDownloads)
        assertEquals(3, parse("max_downloads" to 3).maxDownloads)
        assertEquals(10, parse("max_downloads" to 10).maxDownloads)
        assertEquals(10, parse("max_downloads" to 50).maxDownloads)
    }

    @Test
    fun valuesNoLongerOfferedFallBackToDefaults() {
        val d = AppSettings()
        val s = parse(
            "ui_scale" to 95,
            "audio" to "Klingon",
            "subtitles" to "Klingon",
            "player_engine" to "MPV",
            "buffer_mb" to 7,
            "read_ahead_s" to 45,
            "cache_gb" to 3,
            "category" to "Nope",
            "filter" to "BOGUS",
            "sort" to "BOGUS",
        )
        assertEquals(d.uiScale, s.uiScale)
        assertEquals(d.audioLanguage, s.audioLanguage)
        assertEquals(d.subtitleLanguage, s.subtitleLanguage)
        assertEquals(d.playerEngine, s.playerEngine)
        assertEquals(d.bufferMb, s.bufferMb)
        assertEquals(d.readAheadSeconds, s.readAheadSeconds)
        assertEquals(d.cacheGb, s.cacheGb)
        assertEquals(d.category, s.category)
        assertEquals(d.filter, s.filter)
        assertEquals(d.sort, s.sort)
    }

    @Test
    fun trackLanguageChoices() {
        assertEquals(SUBTITLES_OFF, parse("subtitles" to SUBTITLES_OFF).subtitleLanguage)
        assertEquals(SUBTITLES_FIRST, parse("subtitles" to SUBTITLES_FIRST).subtitleLanguage)
        assertEquals("Lithuanian", parse("subtitles" to "Lithuanian").subtitleLanguage)
        assertEquals(AUDIO_FILE_DEFAULT, parse("audio" to AUDIO_FILE_DEFAULT).audioLanguage)
        // "Off"/"First track" are subtitle-only choices
        assertEquals(AppSettings().audioLanguage, parse("audio" to SUBTITLES_OFF).audioLanguage)
    }

    @Test
    fun trackLanguageOptionLists() {
        assertEquals(AUDIO_FILE_DEFAULT, AUDIO_OPTIONS.first())
        assertEquals(listOf(SUBTITLES_OFF, SUBTITLES_FIRST), SUBTITLE_OPTIONS.take(2))
        assertEquals(TRACK_LANGUAGES.keys.toList(), AUDIO_OPTIONS.drop(1))
        assertEquals(TRACK_LANGUAGES.keys.toList(), SUBTITLE_OPTIONS.drop(2))
        for ((name, codes) in TRACK_LANGUAGES) {
            assertTrue("$name has no codes", codes.isNotEmpty())
            for (code in codes) {
                assertTrue("$name: bad code $code", code.length in 2..3 && code == code.lowercase())
            }
        }
    }

    @Test
    fun searchHistoryIsReadSkippingBlanksAndCapped() {
        assertEquals(listOf("a", "b", "c"), parse("search_history" to "a\n\nb\n  \nc").searchHistory)
        val many = (1..25).joinToString("\n") { "q$it" }
        val history = parse("search_history" to many).searchHistory
        assertEquals(SEARCH_HISTORY_LIMIT, history.size)
        assertEquals("q1", history.first())
        assertEquals(emptyList<String>(), parse("search_history" to "").searchHistory)
    }

    @Test
    fun addToSearchHistoryMovesTheTermFirstOnce() {
        assertEquals(listOf("b", "a", "c"), addToSearchHistory(listOf("a", "b", "c"), "b"))
        assertEquals(listOf("new", "a"), addToSearchHistory(listOf("a"), "new"))
        val full = (1..SEARCH_HISTORY_LIMIT).map { "q$it" }
        val after = addToSearchHistory(full, "new")
        assertEquals(SEARCH_HISTORY_LIMIT, after.size)
        assertEquals("new", after.first())
        assertEquals("q${SEARCH_HISTORY_LIMIT - 1}", after.last()) // the oldest dropped
    }

    @Test
    fun savedSettingsReadBackTheSame() {
        val s = AppSettings(
            dark = false,
            uiScale = 125,
            audioLanguage = AUDIO_FILE_DEFAULT,
            subtitleLanguage = SUBTITLES_OFF,
            autoPlayNext = false,
            playerEngine = ENGINE_ANDROID,
            prewarmTorrents = false,
            liteMode = true,
            bufferMb = 20,
            readAheadSeconds = 300,
            cacheGb = CACHE_OFF,
            wifiOnlyDownloads = false,
            maxDownloads = 7,
            category = "Literature",
            subcategory = "Raw",
            filter = SearchFilter.TRUSTED,
            sort = SortOption.DATE,
            lastQuery = "frieren",
            searchHistory = listOf("frieren", "one piece"),
            groupResults = false,
            hiddenGroups = mapOf("erairaws" to "Erai-raws", "?unknown" to "Unknown (no group)"),
        )
        val prefs = FakePrefs()
        writeSettings(s, prefs)
        assertEquals(s, parseSettings(prefs))
        assertEquals("frieren\none piece", prefs.values["search_history"])
        // A hidden group's name with a tab or line break still reads back as one group
        val odd = AppSettings(hiddenGroups = mapOf("ember" to "EMBER\tencodes\n"))
        writeSettings(odd, prefs)
        assertEquals(mapOf("ember" to "EMBER encodes"), parseSettings(prefs).hiddenGroups)
    }

    @Test
    fun defaultsReadBackTheSame() {
        val prefs = FakePrefs()
        writeSettings(AppSettings(), prefs)
        assertEquals(AppSettings(), parseSettings(prefs))
    }
}
