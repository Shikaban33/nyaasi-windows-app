package com.nyaatorrent.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.time.LocalDate

/** Show details from AniList's public API (no account or key needed). */
data class AnimeInfo(
    val title: String,
    val english: String = "",
    val native: String = "",
    val url: String = "",
    val coverUrl: String = "",
    /** A small version of the cover, for thumbnails. */
    val thumbUrl: String = "",
    val color: String = "",
    val synopsis: String = "",
    val format: String = "",
    val episodes: Int? = null,
    val duration: Int? = null,
    val status: String = "",
    val season: String = "",
    val score: Int? = null,
    val genres: List<String> = emptyList(),
    val studio: String = "",
    val nextEpisode: Int? = null,
    val nextEpisodeIn: Int? = null,
    val malId: Int? = null,
) {
    val malUrl: String get() = malId?.let { "https://myanimelist.net/anime/$it" }.orEmpty()
}

/** One poster on the home page. */
data class HomeEntry(
    val title: String,
    val english: String = "",
    val coverUrl: String = "",
    val score: Int? = null,
    val format: String = "",
    val episodes: Int? = null,
    val nextEpisode: Int? = null,
    val nextEpisodeIn: Int? = null,
)

data class HomeSection(val heading: String, val entries: List<HomeEntry>)

class RateLimitedException : IOException(
    "AniList is busy right now (too many requests). Try again in a minute."
)

object AniList {
    private const val URL = "https://graphql.anilist.co"
    private const val RETRIES = 2
    private const val MAX_RETRY_WAIT_S = 10
    private val json = Json { ignoreUnknownKeys = true }
    private val cache = object : LinkedHashMap<String, AnimeInfo?>(64, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, AnimeInfo?>) =
            size > 128
    }

    private const val DETAILS_QUERY = """
query (${'$'}search: String) {
  Media(search: ${'$'}search, type: ANIME) {
    siteUrl
    idMal
    title { romaji english native }
    coverImage { extraLarge large color }
    description(asHtml: false)
    format
    episodes
    duration
    status
    season
    seasonYear
    averageScore
    genres
    studios(isMain: true) { nodes { name } }
    nextAiringEpisode { episode timeUntilAiring }
  }
}
"""

    /** One lookup at a time: result cards for the same show ask together. */
    private val lookups = Mutex()

    /** Details for a show title; null when AniList knows no such show. */
    suspend fun details(title: String): AnimeInfo? {
        synchronized(cache) { if (cache.containsKey(title)) return cache[title] }
        return lookups.withLock {
            // Another card may have looked it up while this one waited
            synchronized(cache) { if (cache.containsKey(title)) return@withLock cache[title] }
            val data = try {
                post(DETAILS_QUERY, mapOf("search" to title))
            } catch (notFound: NotFound) {
                null
            }
            val media = data?.obj("data")?.obj("Media")
            val info = media?.let { parseDetails(it, title) }
            synchronized(cache) { cache[title] = info }
            info
        }
    }

    /** AniList's Media object as [AnimeInfo] ([fallback]: the title when it has none). Unit-tested. */
    internal fun parseDetails(m: JsonObject, fallback: String): AnimeInfo {
        val titles = m.obj("title")
        val season = listOfNotNull(
            m.str("season")?.lowercase()?.replaceFirstChar { it.titlecase() },
            m.int("seasonYear")?.toString(),
        ).joinToString(" ")
        val airing = m.obj("nextAiringEpisode")
        return AnimeInfo(
            title = titles?.str("romaji") ?: titles?.str("english") ?: fallback,
            english = titles?.str("english").orEmpty(),
            native = titles?.str("native").orEmpty(),
            url = m.str("siteUrl").orEmpty(),
            coverUrl = m.obj("coverImage")?.str("extraLarge").orEmpty(),
            thumbUrl = m.obj("coverImage")?.str("large").orEmpty(),
            color = m.obj("coverImage")?.str("color").orEmpty(),
            synopsis = cleanSynopsis(m.str("description")),
            format = m.str("format").orEmpty().replace('_', ' '),
            episodes = m.int("episodes"),
            duration = m.int("duration"),
            status = m.str("status").orEmpty().replace('_', ' ').lowercase()
                .split(' ').joinToString(" ") { w -> w.replaceFirstChar { it.titlecase() } },
            season = season,
            score = m.int("averageScore"),
            genres = (m["genres"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content }
                .orEmpty(),
            studio = (m.obj("studios")?.get("nodes") as? JsonArray)?.firstOrNull()
                ?.jsonObject?.str("name").orEmpty(),
            nextEpisode = airing?.int("episode"),
            nextEpisodeIn = airing?.int("timeUntilAiring"),
            malId = m.int("idMal"),
        )
    }

    // ── Home page rows ───────────────────────────────────────────────────────

    private val SEASONS = listOf("WINTER", "SPRING", "SUMMER", "FALL")
    private const val ITEMS_PER_SECTION = 20

    fun seasonOf(date: LocalDate): Pair<String, Int> = SEASONS[(date.monthValue - 1) / 3] to date.year

    private fun nextSeason(season: String, year: Int): Pair<String, Int> {
        val index = SEASONS.indexOf(season) + 1
        return SEASONS[index % 4] to year + index / 4
    }

    fun pretty(season: String): String = season.lowercase().replaceFirstChar { it.titlecase() }

    /** All home page rows in one request. */
    suspend fun homeSections(today: LocalDate = LocalDate.now()): List<HomeSection> {
        val (season, year) = seasonOf(today)
        val (upcoming, upcomingYear) = nextSeason(season, year)
        val sections = listOf(
            Triple("trending", "Trending now", "sort: TRENDING_DESC"),
            Triple("season", "${pretty(season)} $year season",
                "season: $season, seasonYear: $year, sort: POPULARITY_DESC"),
            Triple("ongoing", "Ongoing", "status: RELEASING, sort: POPULARITY_DESC"),
            Triple("upcoming", "Coming in ${pretty(upcoming)} $upcomingYear",
                "season: $upcoming, seasonYear: $upcomingYear, sort: POPULARITY_DESC"),
            Triple("popular", "All-time popular", "sort: POPULARITY_DESC"),
            Triple("top", "Top rated", "sort: SCORE_DESC"),
        )
        val fields = """
      title { romaji english }
      coverImage { large }
      averageScore
      format
      episodes
      nextAiringEpisode { episode timeUntilAiring }"""
        val query = "query {\n" + sections.joinToString("\n") { (key, _, args) ->
            "  $key: Page(perPage: $ITEMS_PER_SECTION) {\n" +
                "    media(type: ANIME, isAdult: false, $args) {$fields\n    }\n  }"
        } + "\n}"
        val pages = post(query, emptyMap()).obj("data") ?: return emptyList()
        return sections.mapNotNull { (key, heading, _) ->
            val media = pages.obj(key)?.get("media") as? JsonArray ?: return@mapNotNull null
            val entries = media.mapNotNull { element ->
                val m = element as? JsonObject ?: return@mapNotNull null
                val titles = m.obj("title")
                val title = titles?.str("romaji") ?: titles?.str("english") ?: return@mapNotNull null
                val airing = m.obj("nextAiringEpisode")
                HomeEntry(
                    title = title,
                    english = titles?.str("english").orEmpty(),
                    coverUrl = m.obj("coverImage")?.str("large").orEmpty(),
                    score = m.int("averageScore"),
                    format = m.str("format").orEmpty().replace('_', ' '),
                    episodes = m.int("episodes"),
                    nextEpisode = airing?.int("episode"),
                    nextEpisodeIn = airing?.int("timeUntilAiring"),
                )
            }
            if (entries.isEmpty()) null else HomeSection(heading, entries)
        }
    }

    // ── HTTP ─────────────────────────────────────────────────────────────────

    private class NotFound : IOException("Not found")

    private suspend fun post(query: String, variables: Map<String, String>): JsonObject =
        withContext(Dispatchers.IO) {
            val body = buildJsonObject {
                put("query", query)
                put("variables", buildJsonObject { variables.forEach { (k, v) -> put(k, v) } })
            }.toString().toRequestBody("application/json".toMediaType())
            val request = Request.Builder().url(URL).post(body)
                .header("Accept", "application/json").build()
            var attempt = 0
            while (true) {
                Http.client.newCall(request).execute().use { response ->
                    when {
                        response.isSuccessful -> {
                            val text = response.body.string()
                            // Not JSON (e.g. a captive portal's page): kotlinx throws
                            // IllegalArgumentException, which callers catching IOException miss
                            val parsed = try {
                                json.parseToJsonElement(text).jsonObject
                            } catch (e: IllegalArgumentException) {
                                throw IOException("AniList sent an unreadable answer", e)
                            }
                            return@withContext parsed
                        }
                        // AniList answers "Not Found." when nothing matches the search
                        response.code == 404 -> throw NotFound()
                        response.code == 429 -> {
                            val wait = response.header("Retry-After")?.toIntOrNull()
                                ?: (2 * (attempt + 1))
                            if (attempt >= RETRIES || wait > MAX_RETRY_WAIT_S) {
                                throw RateLimitedException()
                            }
                            attempt++
                            delay(wait * 1000L)
                        }
                        else -> throw IOException("AniList answered HTTP ${response.code}")
                    }
                }
            }
            @Suppress("UNREACHABLE_CODE")
            throw IOException("unreachable")
        }
}

// ── Guessing the show from a release name ────────────────────────────────────

private val BRACKETS = Regex("""\[[^\]]*\]|\{[^}]*\}""") // Android needs ] and } escaped
private val PARENS = Regex("""\([^)]*\)""")
private val EXTENSION = Regex("""\.(mkv|mp4|avi|m4v|webm|ts|mov|wmv|flv)$""", RegexOption.IGNORE_CASE)
private val CUT = Regex(
    """(\s[-–]\s*\d{1,4}(v\d)?\b""" + // " - 05", " - 12v2"
        """|\s[-–]\s*S\d+""" + // " - S02E01"
        """|\bS\d{1,2}(E\d{1,3})?\b""" + // "S01E05", "S02"
        """|\b(E|EP|Episode)\s?\d{1,4}\b""" +
        """|\b(Season|Saison)\s?\d+""" +
        """|\b\d{1,2}(st|nd|rd|th) Season""" +
        """|\b(480|540|720|1080|2160)p\b""" +
        """|\b(BD|BDRip|BluRay|WEB(-?DL|Rip)?|HEVC|x26[45]|AV1|Batch|Complete|Dual)\b""" +
        """|\s\|\s)""",
    RegexOption.IGNORE_CASE,
)

/** "[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2].mkv" -> "Sousou no Frieren" */
fun guessTitle(releaseName: String): String {
    var name = EXTENSION.replace(releaseName.trim(), "")
    name = BRACKETS.replace(name, " ")
    name = PARENS.replace(name, " ")
    name = name.replace('_', ' ')
    if (name.count { it == '.' } >= 2 && !name.trim().contains(' ')) {
        name = name.replace('.', ' ') // Dotted.Release.Names
    }
    name = name.replace(Regex("""\s+"""), " ")
    CUT.find(name)?.let { if (it.range.first > 0) name = name.substring(0, it.range.first) }
    name = name.trim(' ', '-', '–', '_', '.', ':')
    return name.ifEmpty { releaseName }
}

private val SEQUEL = Regex(
    """\s*(\b\d+(st|nd|rd|th) Season\b|\bSeason \d+\b|\bPart \d+\b|\b2nd Cour\b)""",
    RegexOption.IGNORE_CASE,
)

/** What to search Nyaa for: release names rarely say "2nd Season". */
fun searchTerm(title: String): String =
    SEQUEL.replace(title, "").trim(' ', ':', '-').ifEmpty { title }

private fun cleanSynopsis(text: String?): String {
    if (text.isNullOrBlank()) return ""
    var t = text.replace(Regex("""<br\s*/?>""", RegexOption.IGNORE_CASE), "\n")
    t = t.replace(Regex("<[^>]+>"), "")
    // Decode entities like &amp; and &#039;
    t = android.text.Html.fromHtml(t.replace("\n", "<br>"), android.text.Html.FROM_HTML_MODE_LEGACY)
        .toString()
    return t.replace(Regex("\n{3,}"), "\n\n").trim()
}

/** "6d 4h", "3h 20m", "12m" */
fun formatWait(seconds: Int): String {
    val days = seconds / 86400
    val hours = seconds % 86400 / 3600
    val minutes = seconds % 3600 / 60
    return when {
        days > 0 -> "${days}d ${hours}h"
        hours > 0 -> "${hours}h ${minutes}m"
        else -> "${maxOf(1, minutes)}m"
    }
}

// Small JSON helpers
private fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject
private fun JsonObject.str(key: String): String? =
    (this[key] as? JsonPrimitive)?.takeIf { it !is JsonNull && it.isString }?.content
private fun JsonObject.int(key: String): Int? = (this[key] as? JsonPrimitive)?.intOrNull
