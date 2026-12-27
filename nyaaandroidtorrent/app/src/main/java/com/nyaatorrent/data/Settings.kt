package com.nyaatorrent.data

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

const val AUDIO_FILE_DEFAULT = "File default"
const val SUBTITLES_OFF = "Off"
const val SUBTITLES_FIRST = "First track"

/** Language name -> ISO codes players report (2-letter and 3-letter). */
val TRACK_LANGUAGES: LinkedHashMap<String, List<String>> = linkedMapOf(
    "Japanese" to listOf("ja", "jpn"),
    "English" to listOf("en", "eng"),
    "Chinese" to listOf("zh", "chi", "zho"),
    "Korean" to listOf("ko", "kor"),
    "Spanish" to listOf("es", "spa"),
    "Portuguese" to listOf("pt", "por"),
    "French" to listOf("fr", "fre", "fra"),
    "German" to listOf("de", "ger", "deu"),
    "Italian" to listOf("it", "ita"),
    "Russian" to listOf("ru", "rus"),
    "Arabic" to listOf("ar", "ara"),
    "Indonesian" to listOf("id", "ind"),
    "Vietnamese" to listOf("vi", "vie"),
    "Thai" to listOf("th", "tha"),
    "Polish" to listOf("pl", "pol"),
    "Lithuanian" to listOf("lt", "lit"),
)
val AUDIO_OPTIONS = listOf(AUDIO_FILE_DEFAULT) + TRACK_LANGUAGES.keys
val SUBTITLE_OPTIONS = listOf(SUBTITLES_OFF, SUBTITLES_FIRST) + TRACK_LANGUAGES.keys

/** Which video player plays episodes. */
const val ENGINE_VLC = "VLC (plays everything)"
const val ENGINE_ANDROID = "Android (lighter)"
val PLAYER_ENGINES = listOf(ENGINE_VLC, ENGINE_ANDROID)

val BUFFER_OPTIONS_MB = listOf(2, 5, 10, 20, 50)
val READ_AHEAD_OPTIONS = linkedMapOf(
    "30 seconds" to 30, "1 minute" to 60, "2 minutes" to 120, "5 minutes" to 300,
)
const val CACHE_OFF = 0

/** Interface size, in percent of the system's normal size. */
val UI_SCALE_OPTIONS = listOf(70, 80, 90, 100, 110, 125, 140, 160)
const val UI_SCALE_NORMAL = 100
const val SEARCH_HISTORY_LIMIT = 20
val CACHE_OPTIONS_GB = listOf(CACHE_OFF, 2, 5, 10, 20)

data class AppSettings(
    val dark: Boolean = true,
    val uiScale: Int = UI_SCALE_NORMAL,
    val audioLanguage: String = "Japanese",
    val subtitleLanguage: String = "English",
    /** Start the next episode of a batch when one ends. */
    val autoPlayNext: Boolean = true,
    val playerEngine: String = ENGINE_VLC,
    /** Opening a result's details or episodes gets its torrent ready to play. */
    val prewarmTorrents: Boolean = true,
    /** Lighter app: no AniList (covers, details, Home page), no animations. */
    val liteMode: Boolean = false,
    val bufferMb: Int = 5,
    val readAheadSeconds: Int = 60,
    val cacheGb: Int = 5,
    val wifiOnlyDownloads: Boolean = true,
    /** Downloads running at once; the others wait in line. */
    val maxDownloads: Int = 2,
    val category: String = "Anime",
    val subcategory: String = "English-translated",
    val filter: SearchFilter = SearchFilter.NONE,
    val sort: SortOption = SortOption.SEEDERS,
    /** The last search, run again when the Search page first opens. */
    val lastQuery: String = "",
    /** Recent searches, newest first (at most [SEARCH_HISTORY_LIMIT]). */
    val searchHistory: List<String> = emptyList(),
    /** Search results grouped by release group, with merged qualities; off: the flat list. */
    val groupResults: Boolean = true,
    /**
     * Release groups hidden from search results: their key (release-picker's ReleaseGroup.key,
     * or UNKNOWN_GROUP_KEY) -> the name shown in Settings to unhide them.
     */
    val hiddenGroups: Map<String, String> = emptyMap(),
)

/** Settings kept in SharedPreferences, observable as a StateFlow. */
class SettingsStore(context: Context) {
    private val prefs = context.getSharedPreferences("settings", Context.MODE_PRIVATE)
    private val _state = MutableStateFlow(load())
    val state: StateFlow<AppSettings> = _state.asStateFlow()
    val current: AppSettings get() = _state.value

    private fun load(): AppSettings = parseSettings(object : SettingsReader {
        override fun getBoolean(key: String, defaultValue: Boolean): Boolean = prefs.getBoolean(key, defaultValue)
        override fun getInt(key: String, defaultValue: Int): Int = prefs.getInt(key, defaultValue)
        override fun getString(key: String, defaultValue: String?): String? = prefs.getString(key, defaultValue)
    })

    fun update(change: (AppSettings) -> AppSettings) {
        val s = change(_state.value)
        _state.value = s
        val editor = prefs.edit()
        writeSettings(s, object : SettingsWriter {
            override fun putBoolean(key: String, value: Boolean) {
                editor.putBoolean(key, value)
            }
            override fun putInt(key: String, value: Int) {
                editor.putInt(key, value)
            }
            override fun putString(key: String, value: String) {
                editor.putString(key, value)
            }
        })
        editor.apply()
    }
}

// ── Pure parts of SettingsStore (unit-tested in SettingsTest) ────────────────

/** The SharedPreferences reads [parseSettings] needs: lets it be tested without Android. */
internal interface SettingsReader {
    fun getBoolean(key: String, defaultValue: Boolean): Boolean
    fun getInt(key: String, defaultValue: Int): Int
    fun getString(key: String, defaultValue: String?): String?
}

/** The SharedPreferences writes [writeSettings] makes. */
internal interface SettingsWriter {
    fun putBoolean(key: String, value: Boolean)
    fun putInt(key: String, value: Int)
    fun putString(key: String, value: String)
}

/** The saved settings; anything missing or no longer offered falls back to its default. */
internal fun parseSettings(p: SettingsReader): AppSettings {
    val d = AppSettings()
    return AppSettings(
        dark = p.getBoolean("dark", d.dark),
        uiScale = p.getInt("ui_scale", d.uiScale).takeIf { it in UI_SCALE_OPTIONS } ?: d.uiScale,
        audioLanguage = p.getString("audio", null)?.takeIf { it in AUDIO_OPTIONS } ?: d.audioLanguage,
        subtitleLanguage = p.getString("subtitles", null)?.takeIf { it in SUBTITLE_OPTIONS }
            ?: d.subtitleLanguage,
        autoPlayNext = p.getBoolean("auto_play_next", d.autoPlayNext),
        playerEngine = p.getString("player_engine", null)?.takeIf { it in PLAYER_ENGINES }
            ?: d.playerEngine,
        prewarmTorrents = p.getBoolean("prewarm", d.prewarmTorrents),
        liteMode = p.getBoolean("lite_mode", d.liteMode),
        bufferMb = p.getInt("buffer_mb", d.bufferMb).takeIf { it in BUFFER_OPTIONS_MB } ?: d.bufferMb,
        readAheadSeconds = p.getInt("read_ahead_s", d.readAheadSeconds)
            .takeIf { it in READ_AHEAD_OPTIONS.values } ?: d.readAheadSeconds,
        cacheGb = p.getInt("cache_gb", d.cacheGb).takeIf { it in CACHE_OPTIONS_GB } ?: d.cacheGb,
        wifiOnlyDownloads = p.getBoolean("wifi_only", d.wifiOnlyDownloads),
        maxDownloads = p.getInt("max_downloads", d.maxDownloads).coerceIn(1, 10),
        category = p.getString("category", null)?.takeIf { it in Categories.all } ?: d.category,
        subcategory = p.getString("subcategory", null) ?: d.subcategory,
        filter = runCatching { SearchFilter.valueOf(p.getString("filter", "")!!) }
            .getOrDefault(d.filter),
        sort = runCatching { SortOption.valueOf(p.getString("sort", "")!!) }.getOrDefault(d.sort),
        lastQuery = p.getString("last_query", null) ?: d.lastQuery,
        searchHistory = p.getString("search_history", null)
            ?.split('\n')?.filter { it.isNotBlank() }?.take(SEARCH_HISTORY_LIMIT)
            ?: d.searchHistory,
        groupResults = p.getBoolean("group_results", d.groupResults),
        hiddenGroups = p.getString("hidden_groups", null)?.let(::parseHiddenGroups) ?: d.hiddenGroups,
    )
}

/** "key\tName" lines (see [writeSettings]); a line with no name shows its key. */
private fun parseHiddenGroups(text: String): Map<String, String> {
    val out = LinkedHashMap<String, String>()
    for (line in text.split('\n')) {
        val key = line.substringBefore('\t').trim()
        if (key.isEmpty()) continue
        out[key] = line.substringAfter('\t', "").trim().ifEmpty { key }
    }
    return out
}

/** Saves every setting (read back by [parseSettings]). */
internal fun writeSettings(s: AppSettings, out: SettingsWriter) {
    out.putBoolean("dark", s.dark)
    out.putInt("ui_scale", s.uiScale)
    out.putString("audio", s.audioLanguage)
    out.putString("subtitles", s.subtitleLanguage)
    out.putBoolean("auto_play_next", s.autoPlayNext)
    out.putString("player_engine", s.playerEngine)
    out.putBoolean("prewarm", s.prewarmTorrents)
    out.putBoolean("lite_mode", s.liteMode)
    out.putInt("buffer_mb", s.bufferMb)
    out.putInt("read_ahead_s", s.readAheadSeconds)
    out.putInt("cache_gb", s.cacheGb)
    out.putBoolean("wifi_only", s.wifiOnlyDownloads)
    out.putInt("max_downloads", s.maxDownloads)
    out.putString("category", s.category)
    out.putString("subcategory", s.subcategory)
    out.putString("filter", s.filter.name)
    out.putString("sort", s.sort.name)
    out.putString("last_query", s.lastQuery)
    out.putString("search_history", s.searchHistory.joinToString("\n"))
    out.putBoolean("group_results", s.groupResults)
    // One "key<TAB>name" line per group: a tab or line break in a name becomes a space
    out.putString(
        "hidden_groups",
        s.hiddenGroups.entries.joinToString("\n") { (key, name) -> key + "\t" + name.replace(Regex("[\t\r\n]"), " ") },
    )
}

/** [history] after searching [term]: it moves (or goes) first, at most [SEARCH_HISTORY_LIMIT] kept. */
internal fun addToSearchHistory(history: List<String>, term: String): List<String> =
    (listOf(term) + history.filter { old -> old != term }).take(SEARCH_HISTORY_LIMIT)
