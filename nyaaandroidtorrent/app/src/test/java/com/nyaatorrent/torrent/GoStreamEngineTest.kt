package com.nyaatorrent.torrent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure parts of GoStreamEngine.kt, the adapter onto the torrent-engine
 * library (the library's Go core has its own tests). No native code runs here:
 * GoStreamSession itself needs libgojni.so (the library's FileFilter is plain Kotlin).
 */
class GoStreamEngineTest {
    private val mb = 1024L * 1024

    @Test
    fun onlyVideosAreListedInEpisodeOrder() {
        val files = listOf(
            VideoFile(0, "Show/setup.exe", 5 * mb),
            VideoFile(1, "Show/Show - 02.mkv", 700 * mb),
            VideoFile(2, "Show/extras.rar", 50 * mb),
            VideoFile(3, "Show/Show - 01.mkv", 700 * mb),
            VideoFile(4, "Show/Show - 03.mkv.exe", 700 * mb),
            VideoFile(5, "Show/empty.mkv", 0),
            VideoFile(6, "Show/Subs/Show - 01.ass", 1000),
            VideoFile(7, "Show/NCOP.MP4", 30 * mb),
        )
        // Numbered episodes first, the creditless opening (NCOP) after them
        assertEquals(listOf(3, 1, 7), goVideoFiles(files).map { it.index })
    }

    @Test
    fun prebufferIsAtLeastOneMegabyte() {
        assertEquals(mb, goPrebufferBytes(0))
        assertEquals(5 * mb, goPrebufferBytes(5 * mb))
    }

    /** The bitrate rule itself is the library's (TorrentStream.setReadAheadSeconds); the app sets its floor. */
    @Test
    fun readAheadFloorIsSixteenMegabytesOrThreePrebuffers() {
        assertEquals(16 * mb, goReadAheadFloor(0))
        assertEquals(16 * mb, goReadAheadFloor(5 * mb))
        assertEquals(30 * mb, goReadAheadFloor(10 * mb))
        // Above the 256 MB cap: the floor wins (the library keeps min over max)
        assertEquals(300 * mb, goReadAheadFloor(100 * mb))
    }

    @Test
    fun streamFilesAreVideosByTheirLastExtension() {
        assertTrue(STREAM_FILES.allows("Show/Show - 01.mkv"))
        assertTrue(STREAM_FILES.allows("Show\\NCOP.MP4"))
        assertFalse(STREAM_FILES.allows("Show/Show - 03.mkv.exe"))
        assertFalse(STREAM_FILES.allows("Show/Subs/Show - 01.ass"))
        assertFalse(STREAM_FILES.allows("Show/mkv"))
    }

    @Test
    fun engineReadAheadIsTheSettingAtAboutOneMegabytePerSecond() {
        assertEquals(16 * mb, goEngineReadAheadBytes(0))
        assertEquals(16 * mb, goEngineReadAheadBytes(5))
        assertEquals(30 * mb, goEngineReadAheadBytes(30))
        assertEquals(60 * mb, goEngineReadAheadBytes(60))
        assertEquals(256 * mb, goEngineReadAheadBytes(300))
    }

    @Test
    fun resumeRangeBacksOffHalfThePrebuffer() {
        assertEquals(0L to 0L, goResumeRange(1000, 0f, 100))
        assertEquals(0L to 0L, goResumeRange(1000, 1f, 100))
        assertEquals(0L to 0L, goResumeRange(0, 0.5f, 100))
        assertEquals(450L to 100L, goResumeRange(1000, 0.5f, 100))
        // So close to the start that the head covers it
        assertEquals(0L to 0L, goResumeRange(1000, 0.01f, 100))
    }

    @Test
    fun bufferStatusIsReadyWhenTheStartIsHere() {
        fun status(done: Long, total: Long = 9 * mb, fileDone: Long = 500 * mb, hasPreload: Boolean = true) =
            goBufferStatus(
                hasPreload = hasPreload, preloadDone = done, preloadTotal = total,
                fileSize = 1000 * mb, fileDone = fileDone, peers = 3, seeds = 2, speed = 100, problem = "",
            )
        val nothing = status(0, fileDone = 0)
        assertFalse(nothing.ready)
        assertEquals(9 * mb, nothing.neededBytes)
        assertEquals(0f, nothing.downloadedPercent, 0.01f)
        assertFalse(status(9 * mb - 1).ready)
        val all = status(9 * mb)
        assertTrue(all.ready)
        assertEquals(50f, all.downloadedPercent, 0.01f)
        assertEquals(3, all.peers)
        assertEquals(2, all.seeds)
        assertEquals(100L, all.speedBytes)
        // Never more done than needed
        assertEquals(9 * mb, status(20 * mb).doneBytes)
        // The preload failed: the player starts and its reads fetch the data
        assertTrue(status(0, total = 0, hasPreload = false).ready)
        // The whole file is cached: ready at once
        val cached = status(0, fileDone = 1000 * mb)
        assertTrue(cached.ready)
        assertEquals(9 * mb, cached.doneBytes)
        assertEquals(100f, cached.downloadedPercent, 0.01f)
    }

    @Test
    fun stallWatchIsQuietWhileDataFlowsOrNothingIsWanted() {
        val watch = GoStallWatch()
        assertEquals(GoHealth("", false), watch.check(0, peers = 3, speed = 100, bytesDone = 0, wantsData = true, complete = false))
        assertEquals(GoHealth("", false), watch.check(60_000, peers = 3, speed = 100, bytesDone = 0, wantsData = true, complete = false))
        // Read-ahead full, player paused: no data is fetched, and that is fine
        assertEquals(GoHealth("", false), watch.check(120_000, peers = 3, speed = 0, bytesDone = 0, wantsData = false, complete = false))
        // The whole file is here: nothing to stall on, even without peers
        assertEquals(GoHealth("", false), watch.check(300_000, peers = 0, speed = 0, bytesDone = 0, wantsData = true, complete = true))
    }

    @Test
    fun stallWatchLooksForPeersAfterTheGraceAndNotTooOften() {
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        assertEquals(GoHealth("no peers yet", false), watch.check(0, 0, 0, 0, wantsData = true, complete = false))
        assertEquals(GoHealth("no peers yet", false), watch.check(14_999, 0, 0, 0, wantsData = true, complete = false))
        assertEquals(GoHealth("no peers, looking for more", true), watch.check(15_000, 0, 0, 0, wantsData = true, complete = false))
        assertEquals(GoHealth("no peers, looking for more", false), watch.check(30_000, 0, 0, 0, wantsData = true, complete = false))
        assertEquals(GoHealth("no peers, looking for more", true), watch.check(45_000, 0, 0, 0, wantsData = true, complete = false))
        // Without peers it says so even when nothing is wanted right now (as StreamSession)
        assertEquals(GoHealth("no peers, looking for more", false), watch.check(46_000, 0, 0, 0, wantsData = false, complete = false))
    }

    @Test
    fun stallWatchNoticesPeersThatSendNothing() {
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        assertEquals(GoHealth("", false), watch.check(0, peers = 2, speed = 0, bytesDone = 100, wantsData = true, complete = false))
        assertEquals(
            GoHealth("peers send no data, looking for more", true),
            watch.check(15_000, peers = 2, speed = 0, bytesDone = 100, wantsData = true, complete = false),
        )
        // Verified bytes moving counts as data (the speed is measured between calls)
        assertEquals(GoHealth("", false), watch.check(16_000, peers = 2, speed = 0, bytesDone = 200, wantsData = true, complete = false))
        // ...and the grace starts again
        assertEquals(GoHealth("", false), watch.check(30_000, peers = 2, speed = 0, bytesDone = 200, wantsData = true, complete = false))
    }

    @Test
    fun resumeRangeStaysInsideTheFile() {
        // Resuming at the very end: the offset is a byte of the file
        val (at, bytes) = goResumeRange(1000, 0.9999f, 100)
        assertTrue(at in 1..999)
        assertEquals(100L, bytes)
        // A prebuffer bigger than the file: the head covers everything
        assertEquals(0L to 0L, goResumeRange(1000, 0.5f, 5000))
        // Not a fraction: no resume point
        assertEquals(0L to 0L, goResumeRange(1000, -0.5f, 100))
        assertEquals(0L to 0L, goResumeRange(1000, 1.5f, 100))
        assertEquals(0L to 0L, goResumeRange(1000, Float.NaN, 100))
    }

    @Test
    fun bufferStatusWithOddNumbersNeverBlocksOrOverflows() {
        fun status(done: Long, total: Long, fileSize: Long, fileDone: Long) = goBufferStatus(
            hasPreload = true, preloadDone = done, preloadTotal = total,
            fileSize = fileSize, fileDone = fileDone, peers = 0, seeds = 0, speed = 0, problem = "stuck",
        )
        // A preload that reports no size (its numbers couldn't be read): don't wait for it forever
        val unknown = status(0, 0, 1000 * mb, 0)
        assertTrue(unknown.ready)
        assertEquals(0L, unknown.neededBytes)
        assertEquals(0L, unknown.doneBytes)
        // Negative numbers count as nothing
        val negative = status(-5, -9, 1000 * mb, -1)
        assertEquals(0L, negative.neededBytes)
        assertEquals(0L, negative.doneBytes)
        assertEquals(0f, negative.downloadedPercent, 0.01f)
        // An unknown file size: no percentage, and "complete" can't be told
        val noSize = status(mb, 9 * mb, 0, 0)
        assertFalse(noSize.ready)
        assertEquals(0f, noSize.downloadedPercent, 0.01f)
        // More done than the file's size: 100 %
        assertEquals(100f, status(0, 9 * mb, 1000 * mb, 2000 * mb).downloadedPercent, 0.01f)
        assertEquals("stuck", unknown.problem)
    }

    @Test
    fun stallWatchKeepsItsReannounceRateAcrossFiles() {
        // Switching episodes on a dead torrent must not ask the trackers more often
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        watch.check(0, 0, 0, 0, wantsData = true, complete = false)
        assertTrue(watch.check(15_000, 0, 0, 0, wantsData = true, complete = false).reannounce)
        watch.reset()
        watch.check(16_000, 0, 0, 0, wantsData = true, complete = false)
        // Past the new file's grace, but only 16 s after the last reannounce
        assertEquals(GoHealth("no peers, looking for more", false), watch.check(31_000, 0, 0, 0, wantsData = true, complete = false))
        assertEquals(GoHealth("no peers, looking for more", true), watch.check(45_000, 0, 0, 0, wantsData = true, complete = false))
    }

    @Test
    fun wantsDataFromABlockedReadThePendingStartOrTheWaitingPlayer() {
        fun wants(now: Long = 10_000, since: Long = 0, start: Boolean = false, player: Boolean = false) =
            goWantsData(now, readSince = since, readWaitMs = 1_000, startPending = start, playerWaiting = player)
        // Nothing waits: read-ahead full, player paused or playing from its buffer
        assertFalse(wants())
        // ExoPlayer: a read blocked for a second or more
        assertFalse(wants(since = 9_500))
        assertTrue(wants(since = 9_000))
        // The start (head, tail, resume point) still coming
        assertTrue(wants(start = true))
        // VLC reads through the library's HTTP server, never through read():
        // the player buffering is the only sign that it waits
        assertTrue(wants(player = true))
    }

    @Test
    fun stallWatchNoticesPeersThatSendNothingToVlc() {
        // VLC: no read() ever blocks, so the player's buffering is what wants data
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        fun check(now: Long, bytesDone: Long, waiting: Boolean) = watch.check(
            now, peers = 2, speed = 0, bytesDone = bytesDone, complete = false,
            wantsData = goWantsData(now, readSince = 0, readWaitMs = 1_000, startPending = false, playerWaiting = waiting),
        )
        assertEquals(GoHealth("", false), check(0, 100, waiting = true))
        assertEquals(GoHealth("peers send no data, looking for more", true), check(15_000, 100, waiting = true))
        // The torrent's verified bytes growing is data flowing, whatever reads them
        assertEquals(GoHealth("", false), check(16_000, 200, waiting = true))
        // Not buffering (paused, or playing from VLC's own buffer): not stalled
        assertEquals(GoHealth("", false), check(40_000, 200, waiting = false))
    }

    @Test
    fun aReadWhoseReaderClosedGoesOnOnlyForTheSameFile() {
        // select() swapped in a new reader on the same file: read on with it
        assertEquals(GoReadRetry.RETRY, goAfterReaderClosed(readIndex = 3, selectedIndex = 3, swapped = true))
        // Another episode was selected: the read was for the old one
        assertEquals(GoReadRetry.EPISODE_CHANGED, goAfterReaderClosed(readIndex = 3, selectedIndex = 4, swapped = true))
        // Closed, but nothing new to read from
        assertEquals(GoReadRetry.FAIL, goAfterReaderClosed(readIndex = 3, selectedIndex = 3, swapped = false))
        assertEquals(GoReadRetry.FAIL, goAfterReaderClosed(readIndex = 3, selectedIndex = null, swapped = false))
    }

    @Test
    fun aReadNeverGoesOnWithAnotherFilesReader() {
        // Every combination: a read carries on only on its own file, and only with a newly published reader
        for (read in 0..3) for (selected in listOf<Int?>(null, 0, 1, 2, 3)) for (swapped in listOf(false, true)) {
            val result = goAfterReaderClosed(read, selected, swapped)
            val what = "read=$read selected=$selected swapped=$swapped"
            assertEquals(what, selected == read && swapped, result == GoReadRetry.RETRY)
            assertEquals(what, selected != null && selected != read, result == GoReadRetry.EPISODE_CHANGED)
        }
    }

    @Test
    fun aPlayerThatStopsWaitingStartsTheStallGraceOver() {
        // VLC buffering, then playing from its buffer (or paused), then buffering again:
        // the grace counts from the second wait, not from the first
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        fun check(now: Long, waiting: Boolean) = watch.check(
            now, peers = 2, speed = 0, bytesDone = 100, complete = false,
            wantsData = goWantsData(now, readSince = 0, readWaitMs = 1_000, startPending = false, playerWaiting = waiting),
        )
        assertEquals(GoHealth("", false), check(0, waiting = true))
        assertEquals(GoHealth("", false), check(10_000, waiting = false))
        assertEquals(GoHealth("", false), check(20_000, waiting = true))
        assertEquals(GoHealth("", false), check(34_999, waiting = true))
        assertEquals(GoHealth("peers send no data, looking for more", true), check(35_000, waiting = true))
    }

    @Test
    fun stallWatchStartsOverForANewFile() {
        val watch = GoStallWatch(graceMs = 15_000, reannounceEveryMs = 30_000)
        watch.check(0, 0, 0, 0, wantsData = true, complete = false)
        assertEquals("no peers, looking for more", watch.check(20_000, 0, 0, 0, wantsData = true, complete = false).problem)
        watch.reset()
        assertEquals("no peers yet", watch.check(21_000, 0, 0, 0, wantsData = true, complete = false).problem)
    }

    @Test
    fun aDurationOnlySetsTheReadAheadOfItsOwnFile() {
        assertTrue(goDurationApplies(forIndex = 3, selectedIndex = 3))
        // The previous episode's duration, arriving after the switch to the next one
        assertFalse(goDurationApplies(forIndex = 3, selectedIndex = 4))
        // Nothing selected (yet, or any more)
        assertFalse(goDurationApplies(forIndex = 3, selectedIndex = null))
    }
}
