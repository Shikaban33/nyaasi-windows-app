package com.nyaatorrent.data

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.LocalDate

/**
 * AniList.kt: show-title guessing, search terms, wait formatting, seasons and
 * the Media JSON parser (fed a saved sample from src/test/resources, never the network).
 *
 * Note: parseDetails with a non-blank "description" calls android.text.Html,
 * which doesn't work in JVM tests: keep "description" null/absent in samples.
 */
class AniListTest {
    private fun resource(path: String): String =
        requireNotNull(javaClass.classLoader?.getResourceAsStream(path)) { "missing test resource $path" }
            .use { it.readBytes().toString(Charsets.UTF_8) }

    private fun json(text: String): JsonObject = Json.parseToJsonElement(text).jsonObject

    // ── guessTitle / searchTerm ──────────────────────────────────────────────

    @Test
    fun guessTitleFromTypicalReleases() {
        assertEquals("Sousou no Frieren", guessTitle("[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2].mkv"))
        assertEquals("Show Name", guessTitle("Show.Name.S02E05.1080p.WEB-DL.mkv"))
        assertEquals("Mushoku Tensei", guessTitle("[Group] Mushoku Tensei S2 - 01 [1080p].mkv"))
        assertEquals("Some Show", guessTitle("[Group] Some Show - 12v2 [720p].mkv"))
        assertEquals("Some Show", guessTitle("[Group] Some Show (2024) [Batch] [1080p]"))
    }

    @Test
    fun guessTitleFallsBackToTheReleaseName() {
        assertEquals("[Batch]", guessTitle("[Batch]"))
    }

    @Test
    fun searchTermDropsSequelWords() {
        assertEquals("Mushoku Tensei", searchTerm("Mushoku Tensei 2nd Season"))
        assertEquals("Kaguya-sama: Love is War", searchTerm("Kaguya-sama: Love is War Season 2"))
        assertEquals("Attack on Titan The Final Season", searchTerm("Attack on Titan The Final Season Part 2"))
        assertEquals("Season 2", searchTerm("Season 2")) // nothing left: unchanged
        assertEquals("Frieren", searchTerm("Frieren"))
    }

    // ── formatWait / seasons ─────────────────────────────────────────────────

    @Test
    fun formatWaits() {
        assertEquals("1m", formatWait(0))
        assertEquals("1m", formatWait(59))
        assertEquals("3m", formatWait(200))
        assertEquals("1h 0m", formatWait(3600))
        assertEquals("3h 20m", formatWait(3 * 3600 + 20 * 60))
        assertEquals("1d 1h", formatWait(86400 + 3600 + 61))
    }

    @Test
    fun seasons() {
        assertEquals("WINTER" to 2026, AniList.seasonOf(LocalDate.of(2026, 1, 1)))
        assertEquals("SPRING" to 2026, AniList.seasonOf(LocalDate.of(2026, 4, 30)))
        assertEquals("SUMMER" to 2026, AniList.seasonOf(LocalDate.of(2026, 9, 30)))
        assertEquals("FALL" to 2026, AniList.seasonOf(LocalDate.of(2026, 12, 13)))
        assertEquals("Fall", AniList.pretty("FALL"))
    }

    // ── parseDetails ─────────────────────────────────────────────────────────

    @Test
    fun parsesAFullMediaObject() {
        val info = AniList.parseDetails(json(resource("anilist/media_details.json")), "fallback")
        assertEquals("Sousou no Frieren", info.title)
        assertEquals("Frieren: Beyond Journey's End", info.english)
        assertEquals("Sousou no Frieren (native)", info.native)
        assertEquals("https://anilist.co/anime/154587", info.url)
        assertEquals("https://img.example/xl.jpg", info.coverUrl)
        assertEquals("https://img.example/l.jpg", info.thumbUrl)
        assertEquals("#d6e4a1", info.color)
        assertEquals("", info.synopsis)
        assertEquals("TV SHORT", info.format)
        assertEquals(28, info.episodes)
        assertEquals(24, info.duration)
        assertEquals("Not Yet Released", info.status)
        assertEquals("Fall 2023", info.season)
        assertEquals(90, info.score)
        assertEquals(listOf("Adventure", "Drama", "Fantasy"), info.genres)
        assertEquals("Madhouse", info.studio)
        assertEquals(5, info.nextEpisode)
        assertEquals(3600, info.nextEpisodeIn)
        assertEquals(52991, info.malId)
        assertEquals("https://myanimelist.net/anime/52991", info.malUrl)
    }

    @Test
    fun missingFieldsGiveDefaults() {
        val info = AniList.parseDetails(json("""{"title": {"romaji": null, "english": "Eng"}}"""), "fallback")
        assertEquals("Eng", info.title)
        assertEquals("", info.format)
        assertEquals("", info.status)
        assertEquals("", info.season)
        assertNull(info.episodes)
        assertNull(info.malId)
        assertEquals("", info.malUrl)
        assertEquals(emptyList<String>(), info.genres)
    }

    @Test
    fun noTitleUsesTheFallback() {
        assertEquals("fallback", AniList.parseDetails(json("{}"), "fallback").title)
    }

    @Test
    fun seasonWithoutYear() {
        assertEquals("Winter", AniList.parseDetails(json("""{"season": "WINTER"}"""), "x").season)
        assertEquals("2020", AniList.parseDetails(json("""{"seasonYear": 2020}"""), "x").season)
    }
}
