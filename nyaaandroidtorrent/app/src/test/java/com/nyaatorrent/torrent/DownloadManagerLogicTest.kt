package com.nyaatorrent.torrent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** DownloadManager's pure parts (DownloadManager.kt): download slots, shown state, downloads.json. */
class DownloadManagerLogicTest {
    // ── Slots ────────────────────────────────────────────────────────────────

    private data class Entry(
        val streaming: Boolean = false,
        val userPaused: Boolean = false,
        val finished: Boolean = false,
    )

    /** DownloadManager.poll's loop: oldest first, each running one takes a slot. */
    private fun schedule(entries: List<Entry>, limit: Int, waitForWifi: Boolean = false): List<SlotDecision> {
        var running = 0
        return entries.map { e ->
            val slot = decideSlot(e.streaming, e.userPaused, waitForWifi, e.finished, running, limit)
            if (slot.shouldRun && !e.finished) running++
            slot
        }
    }

    private val run = SlotDecision(shouldRun = true, queued = false)
    private val queue = SlotDecision(shouldRun = false, queued = true)
    private val stop = SlotDecision(shouldRun = false, queued = false)

    @Test
    fun oldestDownloadsGetTheSlots() {
        assertEquals(listOf(run, run, queue, queue), schedule(List(4) { Entry() }, limit = 2))
    }

    @Test
    fun limitOfOneRunsOneAtATime() {
        assertEquals(listOf(run, queue, queue), schedule(List(3) { Entry() }, limit = 1))
    }

    @Test
    fun finishedDownloadsDontTakeASlot() {
        val entries = listOf(Entry(finished = true), Entry(), Entry())
        assertEquals(listOf(run, run, queue), schedule(entries, limit = 1))
    }

    @Test
    fun pausedDownloadsAreNeitherRunningNorQueued() {
        val entries = listOf(Entry(userPaused = true), Entry(), Entry())
        assertEquals(listOf(stop, run, queue), schedule(entries, limit = 1))
    }

    @Test
    fun streamedDownloadAlwaysRunsAndTakesASlot() {
        // Over the limit it still runs (the player would buffer forever otherwise)
        val entries = listOf(Entry(), Entry(streaming = true), Entry())
        assertEquals(listOf(run, run, queue), schedule(entries, limit = 1))
        // Paused by the user or waiting for Wi-Fi: still runs while streamed
        assertEquals(run, decideSlot(true, true, true, false, running = 5, limit = 1))
    }

    @Test
    fun waitingForWifiNothingRunsOrQueues() {
        assertEquals(listOf(stop, stop), schedule(List(2) { Entry() }, limit = 2, waitForWifi = true))
    }

    // ── Shown state ──────────────────────────────────────────────────────────

    private fun state(
        finished: Boolean = false,
        hasError: Boolean = false,
        userPaused: Boolean = false,
        streaming: Boolean = false,
        waitForWifi: Boolean = false,
        queued: Boolean = false,
    ) = downloadStateOf(finished, hasError, userPaused, streaming, waitForWifi, queued) { DownloadState.DOWNLOADING }

    @Test
    fun stateOrder() {
        assertEquals(DownloadState.DONE, state(finished = true, hasError = true, userPaused = true))
        assertEquals(DownloadState.ERROR, state(hasError = true, userPaused = true))
        assertEquals(DownloadState.PAUSED, state(userPaused = true, waitForWifi = true))
        assertEquals(DownloadState.WAITING_FOR_WIFI, state(waitForWifi = true, queued = true))
        assertEquals(DownloadState.QUEUED, state(queued = true))
        assertEquals(DownloadState.DOWNLOADING, state())
    }

    @Test
    fun streamedDownloadIsNeverShownPausedOrWaiting() {
        assertEquals(DownloadState.DOWNLOADING, state(streaming = true, userPaused = true, waitForWifi = true))
    }

    @Test
    fun libtorrentStateIsOnlyAskedWhenNeeded() {
        var asked = false
        downloadStateOf(true, false, false, false, false, false) { asked = true; DownloadState.METADATA }
        assertFalse(asked)
        assertEquals(
            DownloadState.CHECKING,
            downloadStateOf(false, false, false, false, false, false) { DownloadState.CHECKING },
        )
    }

    // ── downloads.json ───────────────────────────────────────────────────────

    @Test
    fun savedDownloadsRoundTrip() {
        val list = listOf(
            SavedDownload("magnet:?xt=urn:btih:aaa", "Show A", userPaused = true, added = 1),
            SavedDownload("magnet:?xt=urn:btih:bbb", "Show \"B\" / \u00fc", added = 2),
        )
        assertEquals(list, decodeSavedDownloads(encodeSavedDownloads(list)))
        assertEquals(emptyList<SavedDownload>(), decodeSavedDownloads(encodeSavedDownloads(emptyList())))
    }

    @Test
    fun oldFilesWithoutNewFieldsAndWithUnknownOnesStillLoad() {
        val text = """[{"magnet":"m","name":"n"},{"magnet":"m2","name":"n2","added":5,"future":true}]"""
        assertEquals(
            listOf(SavedDownload("m", "n", userPaused = false, added = 0), SavedDownload("m2", "n2", added = 5)),
            decodeSavedDownloads(text),
        )
    }

    @Test
    fun malformedFileThrows() {
        // DownloadManager wraps this in runCatching and starts with no downloads
        assertTrue(runCatching { decodeSavedDownloads("not json") }.isFailure)
        assertTrue(runCatching { decodeSavedDownloads("""[{"name":"no magnet"}]""") }.isFailure)
    }
}
