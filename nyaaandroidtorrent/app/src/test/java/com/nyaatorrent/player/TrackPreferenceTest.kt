package com.nyaatorrent.player

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Audio/subtitle language matching used by PlayerController.findTrack (PlayerController.kt). */
class TrackPreferenceTest {
    @Test
    fun anyTrackMatchesNoLanguage() {
        assertTrue(trackMatchesLanguage(null, null, null))
        assertTrue(trackMatchesLanguage("jpn", "Japanese", null))
    }

    @Test
    fun isoCodesMatch() {
        assertTrue(trackMatchesLanguage("jpn", null, "Japanese"))
        assertTrue(trackMatchesLanguage("ja", null, "Japanese"))
        assertTrue(trackMatchesLanguage("JA", null, "Japanese"))
        assertTrue(trackMatchesLanguage("ja-JP", null, "Japanese"))
        assertTrue(trackMatchesLanguage("eng", null, "English"))
        assertTrue(trackMatchesLanguage("fre", null, "French"))
        assertTrue(trackMatchesLanguage("fra", null, "French"))
        assertTrue(trackMatchesLanguage("lit", null, "Lithuanian"))
    }

    @Test
    fun otherCodesDontMatch() {
        assertFalse(trackMatchesLanguage("en", null, "Japanese"))
        assertFalse(trackMatchesLanguage("jav", null, "Japanese")) // a prefix is not a region tag
        assertFalse(trackMatchesLanguage(null, null, "Japanese"))
        assertFalse(trackMatchesLanguage("und", "Track 1", "English"))
    }

    @Test
    fun labelNamingTheLanguageMatches() {
        assertTrue(trackMatchesLanguage(null, "English Subs", "English"))
        assertTrue(trackMatchesLanguage("und", "ENGLISH (Full)", "English"))
        // A language without ISO codes in the table still matches by label
        assertTrue(trackMatchesLanguage(null, "klingon", "Klingon"))
    }

    @Test
    fun signsAndSongsAndForcedTracksArePartial() {
        assertTrue(isPartialSubtitle("Signs & Songs", forced = false))
        assertTrue(isPartialSubtitle("English [Signs]", forced = false))
        assertTrue(isPartialSubtitle("songs only", forced = false))
        assertTrue(isPartialSubtitle("FORCED", forced = false))
        assertTrue(isPartialSubtitle("Full Subtitles", forced = true))
        assertTrue(isPartialSubtitle(null, forced = true))
    }

    @Test
    fun fullSubtitlesAreNotPartial() {
        assertFalse(isPartialSubtitle("English", forced = false))
        assertFalse(isPartialSubtitle("Full Subtitles [SubsPlease]", forced = false))
        assertFalse(isPartialSubtitle(null, forced = false))
        assertFalse(isPartialSubtitle("", forced = false))
    }
}
