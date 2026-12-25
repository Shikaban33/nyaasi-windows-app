package com.nyaatorrent.torrent

import io.github.shikaban33.releasepicker.DeviceCaps
import io.github.shikaban33.releasepicker.SizeVerdict
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ReleaseChecks.kt, the app's glue onto the release-picker package: anime episode numbers,
 * quality chips, safety verdicts (size per anime episode, red-flag names), batch episode order
 * (samples left out, creditless OP/ED after the episodes, extras folders last) and the "can this device decode it" warning.
 * Guards against false alarms on packs (size judged only for a known episode count).
 */
class ReleaseChecksTest {
    private val mib = 1024L * 1024

    // ── Anime names ──────────────────────────────────────────────────────────

    @Test
    fun animeEpisodeNumbersFromReleaseNames() {
        assertEquals(listOf(5), parseRelease("[SubsPlease] Show - 05 (1080p) [ABCD1234].mkv").episodes)
        assertEquals(listOf(5), parseRelease("[Group] Show - 05v2 [1080p]").episodes)
        assertEquals(listOf(7), parseRelease("[Group]_Show_-_07_[720p]").episodes)
        assertEquals(listOf(5), parseRelease("[Group][Show][05][1080p]").episodes)
        assertEquals(listOf(5), parseRelease("Show E05").episodes)
        val s2 = parseRelease("[Group] Show S2 - 05 [1080p]")
        assertEquals(2, s2.season)
        assertEquals(listOf(5), s2.episodes)
        assertFalse(s2.isPack)
    }

    @Test
    fun animeBatchesAreRangesOrPacks() {
        assertEquals((1..12).toList(), parseRelease("[Group] Show - 01-12 [1080p]").episodes)
        assertEquals((1..24).toList(), parseRelease("[Group] Show - 01 ~ 24 (1080p)").episodes)
        assertEquals((1..12).toList(), parseRelease("[Group] Show (01-12) [1080p]").episodes)
        assertTrue(parseRelease("[Group] Show - 01-12 [1080p]").isPack)
        assertTrue(parseRelease("[Judas] Show (Season 1) [1080p][HEVC x265 10bit] (Batch)").isPack)
    }

    @Test
    fun aYearAfterADashIsNotAnEpisode() {
        assertTrue(parseRelease("Show Movie - 2019 [1080p]").episodes.isEmpty())
    }

    @Test
    fun episodeCountForTheSizeCheck() {
        assertEquals(1, episodesInRelease(parseRelease("[SubsPlease] Show - 05 (1080p)")))
        assertEquals(1, episodesInRelease(parseRelease("[Group] Show S2 - 05 [1080p]")))
        assertEquals(12, episodesInRelease(parseRelease("[Group] Show - 01-12 [1080p]")))
        // Season packs, batches and movies: unknown
        assertNull(episodesInRelease(parseRelease("[Judas] Show (Season 1) [1080p][HEVC x265 10bit] (Batch)")))
        assertNull(episodesInRelease(parseRelease("Show Movie - 2019 [1080p]")))
        assertNull(episodesInRelease(parseRelease("[Group] Show - 05 [1080p] [Batch]")))
    }

    // ── Quality chips ────────────────────────────────────────────────────────

    private fun chips(name: String) = qualityChips(parseRelease(name))

    @Test
    fun chipsShowOnlyWhatTheNameSays() {
        assertEquals(listOf("1080p"), chips("[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2C3D4].mkv"))
        assertEquals(listOf("1080p", "HEVC", "10-bit"), chips("[Judas] Show - 05 [1080p][HEVC x265 10bit][Eng-Subs]"))
        assertEquals(listOf("1080p", "AV1", "Opus"), chips("[Group] Show S2 - 05 (BD 1080p AV1 Opus) [Dual Audio]"))
        assertEquals(listOf("1080p", "AVC", "FLAC"), chips("[Group] Show (BD 1080p x264 FLAC)"))
        assertEquals(listOf("1080p", "10-bit", "FLAC"), chips("[Group] Show - 01 [BD 1080p Hi10P FLAC]"))
        assertEquals(
            listOf("2160p", "HEVC", "Dolby Vision", "HDR", "DDP5.1"),
            chips("[Group] Show - 01 [2160p WEB-DL DV HDR10 HEVC DDP5.1]"),
        )
        assertEquals(emptyList<String>(), chips("Some Random Upload"))
    }

    // ── Safety ───────────────────────────────────────────────────────────────

    @Test
    fun nyaaSizes() {
        assertEquals(512L, parseNyaaSize("512 Bytes"))
        assertEquals(12L * 1024, parseNyaaSize("12 KiB"))
        assertEquals(350L * mib, parseNyaaSize("350 MiB"))
        assertEquals(2L * 1024 * mib, parseNyaaSize("2 GiB"))
        assertEquals(1503238554L, parseNyaaSize("1.4 GiB"))
        assertEquals(0L, parseNyaaSize(""))
        assertEquals(0L, parseNyaaSize("lots"))
    }

    @Test
    fun aNormalEpisodeIsNotFlagged() {
        val check = safetyCheck("[SubsPlease] Show - 05 (1080p) [ABCD1234].mkv", "1.4 GiB")
        assertEquals(SizeVerdict.OK, check.size)
        assertFalse(check.flagged)
        assertTrue(safetyBadges(check).isEmpty())
        assertTrue(safetyReasons(check).isEmpty())
    }

    @Test
    fun aTinyEpisodeIsFakeAndASmallOneTooSmall() {
        // 1080p, 24 min: the floor is 24 x 7 = 168 MiB, FAKE under a quarter of it (42 MiB)
        val fake = safetyCheck("[Group] Show - 05 [1080p]", "20 MiB")
        assertEquals(SizeVerdict.FAKE, fake.size)
        assertTrue(fake.flagged)
        assertEquals(listOf(SafetyBadge("Likely fake: too small", danger = true)), safetyBadges(fake))
        assertEquals(1, safetyReasons(fake).size)

        val small = safetyCheck("[Group] Show - 05 [1080p HEVC]", "120 MiB")
        assertEquals(SizeVerdict.TOO_SMALL, small.size)
        assertTrue(small.flagged)
        assertEquals(listOf(SafetyBadge("Unusually small", danger = false)), safetyBadges(small))
        assertTrue(safetyReasons(small).single().contains("About 120 MB per episode"))
    }

    @Test
    fun packsAreJudgedPerEpisodeOrNotAtAll() {
        // 12 episodes in 1.2 GiB: about 102 MiB each, small for 1080p
        assertEquals(SizeVerdict.TOO_SMALL, safetyCheck("[Group] Show - 01-12 [1080p]", "1.2 GiB").size)
        assertEquals(SizeVerdict.OK, safetyCheck("[Group] Show - 01-12 [1080p]", "12 GiB").size)
        // Unknown episode count: no verdict, no false alarm
        val batch = safetyCheck("[Judas] Show (Season 1) [1080p][HEVC x265 10bit] (Batch)", "100 MiB")
        assertEquals(SizeVerdict.UNKNOWN, batch.size)
        assertFalse(batch.flagged)
        // Size not given
        assertEquals(SizeVerdict.UNKNOWN, safetyCheck("[Group] Show - 05 [1080p]", "").size)
    }

    @Test
    fun suspiciousNamesAreFlagged() {
        val exe = safetyCheck("[Group] Show - 05 [1080p].exe", "1.4 GiB")
        assertTrue(exe.suspiciousName)
        assertTrue(exe.flagged)
        assertEquals(SafetyBadge("Suspicious name", danger = true), safetyBadges(exe).first())
        assertTrue(safetyCheck("[Group] Show - 05 (1080p) [password in readme.txt]", "1.4 GiB").suspiciousName)
    }

    @Test
    fun theShowsOwnTitleIsNotARedFlag() {
        assertFalse(safetyCheck("[SubsPlease] Crack Hunter - 05 (1080p)", "1.4 GiB").suspiciousName)
    }

    // ── Can this device decode it? ───────────────────────────────────────────

    /** A phone with 8-bit HEVC and VP9 in hardware only. */
    private val weakCaps = DeviceCaps(
        hevc = true, hevc10bit = false, av1 = false, vp9 = true,
        dolbyVision = false, hdr10 = false, h264_10bit = false,
    )

    @Test
    fun undecodableFormatsAreNamed() {
        assertEquals(
            "1080p 10-bit HEVC (x265)",
            undecodableReason(parseRelease("[Judas] Show - 05 [1080p][HEVC x265 10bit]"), weakCaps),
        )
        assertEquals("1080p AV1", undecodableReason(parseRelease("[Group] Show - 05 [1080p AV1]"), weakCaps))
        assertEquals(
            "1080p 10-bit H.264 (Hi10P)",
            undecodableReason(parseRelease("[Group] Show - 01 [BD 1080p x264 Hi10P FLAC]"), weakCaps),
        )
    }

    @Test
    fun decodableReleasesGetNoWarning() {
        // 720p and SD decode in software easily; no codec named: no reason to warn
        assertNull(undecodableReason(parseRelease("[Group] Show - 05 [720p][HEVC x265 10bit]"), weakCaps))
        assertNull(undecodableReason(parseRelease("[SubsPlease] Show - 05 (1080p)"), weakCaps))
        assertNull(undecodableReason(parseRelease("[Group] Show - 05 [1080p HEVC]"), weakCaps))
        assertNull(undecodableReason(parseRelease("[Judas] Show - 05 [1080p][HEVC x265 10bit]"), DeviceCaps.ANY))
    }

    @Test
    fun decodeWarningIsHonestAboutThePlayer() {
        val vlc = decodeWarning("1080p 10-bit HEVC (x265)", vlc = true)
        assertTrue(vlc.contains("software"))
        assertTrue(vlc.contains("stutter"))
        assertFalse(vlc.contains("may not play"))
        assertTrue(decodeWarning("1080p 10-bit HEVC (x265)", vlc = false).contains("may not play"))
    }

    // ── Warnings before Watch / Download ─────────────────────────────────────

    @Test
    fun warningsBeforeWatchAndDownload() {
        val name = "[Judas] Show - 05 [1080p][HEVC x265 10bit]"
        // Fine size: only the decode warning, and only for Watch
        val watch = releaseWarnings(name, "300 MiB", weakCaps, vlc = true)
        assertTrue(watch.safety.isEmpty())
        assertTrue(watch.decode!!.contains("1080p 10-bit HEVC (x265)"))
        assertTrue(releaseWarnings(name, "300 MiB", caps = null, vlc = true).isEmpty)
        // "Play anyway" once: no more asking this session
        assertTrue(releaseWarnings(name, "300 MiB", weakCaps, vlc = true, decodeAccepted = true).isEmpty)
        // A tiny one: the safety reason too, also for Download
        val tiny = releaseWarnings(name, "20 MiB", caps = null, vlc = true)
        assertEquals(1, tiny.safety.size)
        assertTrue(releaseWarnings(name, "20 MiB", caps = null, vlc = true, safetyAccepted = true).isEmpty)
        // An unflagged, decodable release: no question at all
        assertTrue(releaseWarnings("[SubsPlease] Show - 05 (1080p)", "1.4 GiB", weakCaps, vlc = true).isEmpty)
    }

    /** ReleaseFacts: one parse per result shared by the card and the warnings, same answers as parsing again. */
    @Test
    fun releaseFactsMatchParsingEachPartAlone() {
        val name = "[Group] Show - 05 [1080p HEVC]"
        val facts = releaseFacts(name, "20 MiB")
        assertEquals(parseRelease(name), facts.info)
        assertEquals(safetyCheck(name, "20 MiB"), facts.safety)
        assertEquals(qualityChips(parseRelease(name)), facts.chips)
        assertEquals(safetyBadges(safetyCheck(name, "20 MiB")), facts.badges)
        assertTrue(facts.badges.any { it.danger })
        // The facts overload answers as the name/size one does
        for (caps in listOf(weakCaps, null)) {
            assertEquals(
                releaseWarnings(name, "20 MiB", caps, vlc = false),
                releaseWarnings(facts, caps, vlc = false),
            )
        }
        assertTrue(releaseWarnings(facts, caps = null, vlc = false, safetyAccepted = true).isEmpty)
    }

    // ── Batch episode files ──────────────────────────────────────────────────

    private fun v(index: Int, path: String) = VideoFile(index, path, 300 * mib)

    @Test
    fun animeFileNamesGiveEpisodeNumbers() {
        assertEquals(EpisodeNumber(null, 5), episodeNumberOf("[SubsPlease] Show - 05 (1080p) [ABCD1234].mkv"))
        assertEquals(EpisodeNumber(2, 5), episodeNumberOf("[Group] Show S2 - 05 [1080p].mkv"))
        assertEquals(EpisodeNumber(null, 5), episodeNumberOf("[Group][Show][05][1080p].mkv"))
        assertEquals(EpisodeNumber(null, 5), episodeNumberOf("Show E05.mkv"))
        assertEquals(EpisodeNumber(1, 5), episodeNumberOf("Show.S01E05.1080p.mkv"))
        assertEquals(EpisodeNumber(null, 7), episodeNumberOf("[Group]_Show_-_07_[720p].mkv"))
        assertEquals(EpisodeNumber(null, 5), episodeNumberOf("[Group] Show - 05v2 [1080p].mkv"))
        assertEquals(EpisodeNumber(1, 3), episodeNumberOf("Show/Season 1/Show - 03.mkv"))
    }

    @Test
    fun creditlessOpeningsAndEndingsHaveNoEpisodeNumber() {
        assertEquals(EpisodeNumber(null, null), episodeNumberOf("[Group] Show - NCOP1 [1080p].mkv"))
        assertEquals(EpisodeNumber(null, null), episodeNumberOf("[Group] Show - NCED 02.mkv"))
        assertEquals(EpisodeNumber(null, null), episodeNumberOf("Show/NC OP.mkv"))
        assertEquals(EpisodeNumber(null, null), episodeNumberOf("[Group] Show - OP2.mkv"))
    }

    @Test
    fun batchSkipsSamplesAndListsExtrasLast() {
        val root = "[Judas] Show (Season 1) [1080p]"
        val files = listOf(
            v(0, "$root/[Judas] Show - 10.mkv"),
            v(1, "$root/[Judas] Show - 02.mkv"),
            v(2, "$root/[Judas] Show - 01.mkv"),
            v(3, "$root/Extras/[Judas] Show - NCOP.mkv"),
            v(4, "$root/[Judas] Show - NCED.mkv"),
            v(5, "$root/sample.mkv"),
        )
        // Episodes, then the creditless ED, then the Extras folder; the sample is hidden
        assertEquals(listOf(2, 1, 0, 4, 3), orderEpisodes(files).map { it.index })
    }

    @Test
    fun ovasInABonusFolderStayPlayable() {
        val root = "[Group] Show (BD 1080p)"
        val files = listOf(
            v(0, "$root/Bonus/[Group] Show - OVA.mkv"),
            v(1, "$root/[Group] Show - 02.mkv"),
            v(2, "$root/Bonus/[Group] Show - Special 01.mkv"),
            v(3, "$root/[Group] Show - 01.mkv"),
            v(4, "$root/[Group] Show - 01 Sample.mkv"),
            v(5, "$root/Extras/Sample/sample.mkv"),
        )
        // Episodes first, the Bonus folder's specials after them; both samples are hidden
        val order = orderEpisodes(files).map { it.index }
        assertEquals(listOf(3, 1), order.take(2))
        assertEquals(setOf(0, 2), order.drop(2).toSet())
        assertEquals(4, order.size)
    }

    @Test
    fun onlySamplesAreKeptRatherThanAnEmptyList() {
        val files = listOf(v(0, "Show/sample.mkv"))
        assertEquals(listOf(0), orderEpisodes(files).map { it.index })
    }

    @Test
    fun seasonsInOrderWithNaturalEpisodeNumbers() {
        val files = listOf(
            v(0, "Show/Season 2/Show S2 - 01.mkv"),
            v(1, "Show/Season 1/Show - 12.mkv"),
            v(2, "Show/Season 1/Show - 01.mkv"),
            v(3, "Show/Season 1/Show - 02.mkv"),
        )
        assertEquals(listOf(2, 3, 1, 0), orderEpisodes(files).map { it.index })
    }

    @Test
    fun onlyExtrasAreKeptRatherThanAnEmptyList() {
        val files = listOf(v(0, "Show/Extras/NCOP.mkv"), v(1, "Show/Extras/NCED.mkv"))
        assertEquals(listOf(1, 0), orderEpisodes(files).map { it.index })
    }

    @Test
    fun unnumberedFilesKeepThePathOrder() {
        val files = listOf(v(0, "Movie B.mkv"), v(1, "movie a.mkv"))
        assertEquals(listOf(1, 0), orderEpisodes(files).map { it.index })
    }
}
