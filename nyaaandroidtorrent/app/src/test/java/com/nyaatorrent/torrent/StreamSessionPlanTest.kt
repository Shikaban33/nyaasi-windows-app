package com.nyaatorrent.torrent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

/**
 * StreamSession's piece planning (planPriorities in StreamSession.kt).
 *
 * The rule that matters (a crash/stall bug when broken): a file left at
 * priority 0 (IGNORE) must never hold a byte of a wanted piece. libtorrent
 * keeps such bytes in its ".parts" file, and copying them out later fails on
 * a half-done piece, pausing the torrent for good.
 */
class StreamSessionPlanTest {
    private val I = Prio.IGNORE
    private val L = Prio.LOW
    private val TWO = Prio.TWO
    private val TOP = Prio.TOP

    // ── File <-> piece mapping (the layout model the tests rely on) ─────────

    @Test
    fun filePieceMapping() {
        val t = TorrentLayout(100, listOf(150, 50, 300))
        assertEquals(listOf(0L, 150L, 200L), t.offsets)
        assertEquals(5, t.numPieces)
        assertEquals(0..1, t.filePieces(0))
        assertEquals(1..1, t.filePieces(1))
        assertEquals(2..4, t.filePieces(2))
        assertEquals(setOf(0, 1), t.filesTouching(listOf(1)))
        assertEquals(setOf(2), t.filesTouching(listOf(2)))
    }

    @Test
    fun pieceAlignedFilesShareNothing() {
        val t = TorrentLayout(100, listOf(100, 100))
        assertEquals(0..0, t.filePieces(0))
        assertEquals(1..1, t.filePieces(1))
        assertEquals(setOf(0), t.filesTouching(listOf(0)))
    }

    @Test
    fun emptyAndPadFilesTouchNothing() {
        val t = TorrentLayout(100, listOf(50, 0, 50), pads = emptySet())
        assertNull(t.filePieces(1))
        assertEquals(setOf(0, 2), t.filesTouching(listOf(0)))
        val padded = TorrentLayout(100, listOf(50, 50, 100), pads = setOf(1))
        assertEquals(setOf(0), padded.filesTouching(listOf(0)))
    }

    // ── The plan ─────────────────────────────────────────────────────────────

    @Test
    fun boundaryNeighbourOfThePlayingEpisodeIsRaisedToLow() {
        // ep0 0..149, ep1 150..299, ep2 300..449; piece 1 is shared by ep0 and ep1
        val t = TorrentLayout(100, listOf(150, 150, 150))
        val plan = t.plan(mapOf(1 to TOP))
        assertEquals(listOf(L, TOP, I), plan.files)
        assertEquals(listOf(I, TOP, TOP, I, I), plan.pieces)
        assertEquals(setOf(0), plan.kept)
        assertEquals(0, plan.probe) // ep0's own piece, left IGNORE
    }

    @Test
    fun neighboursOnBothSides() {
        // ep1 150..249 shares piece 1 with ep0 and piece 2 with ep2
        val t = TorrentLayout(100, listOf(150, 100, 150))
        val plan = t.plan(mapOf(1 to TOP))
        assertEquals(listOf(L, TOP, L), plan.files)
        assertEquals(listOf(I, TOP, TOP, I), plan.pieces)
        assertEquals(setOf(0, 2), plan.kept)
        assertProbeIsValid(t, plan)
    }

    @Test
    fun preloadedEpisodeAndItsNeighbours() {
        // 5 x 150 bytes: ep1 pieces 1..2, ep3 pieces 4..5
        val t = TorrentLayout(100, listOf(150, 150, 150, 150, 150))
        val plan = t.plan(linkedMapOf(3 to TWO, 1 to TOP)) // preloaded first, as StreamSession does
        assertEquals(listOf(L, TOP, L, TWO, I), plan.files)
        assertEquals(listOf(I, TOP, TOP, I, TWO, TWO, I, I), plan.pieces)
        assertEquals(setOf(0, 2), plan.kept)
        assertProbeIsValid(t, plan)
    }

    @Test
    fun pieceSharedByPreloadedAndPlayingEpisodesGetsTheHigherPriority() {
        val t = TorrentLayout(100, listOf(150, 150))
        val plan = t.plan(linkedMapOf(1 to TWO, 0 to TOP))
        assertEquals(listOf(TOP, TWO), plan.files)
        assertEquals(listOf(TOP, TOP, TWO), plan.pieces)
        assertTrue(plan.kept.isEmpty()) // wanted files are never "kept" LOW
        assertEquals(-1, plan.probe)

        val reversed = t.plan(linkedMapOf(0 to TWO, 1 to TOP))
        assertEquals(listOf(TWO, TOP, TOP), reversed.pieces)
    }

    @Test
    fun pieceAlignedEpisodeNeedsNoLowFiles() {
        val t = TorrentLayout(100, listOf(200, 200, 200))
        val plan = t.plan(mapOf(1 to TOP))
        assertEquals(listOf(I, TOP, I), plan.files)
        assertEquals(listOf(I, I, TOP, TOP, I, I), plan.pieces)
        assertTrue(plan.kept.isEmpty())
        assertEquals(-1, plan.probe) // StreamSession then skips the piece priorities
    }

    @Test
    fun filesWantedBeforeStayLowWithTheirPiecesIgnored() {
        val t = TorrentLayout(100, listOf(100, 100, 100))
        // 7 is out of range (another torrent's index): dropped
        val plan = t.plan(mapOf(2 to TOP), everWanted = setOf(0, 1, 7))
        assertEquals(listOf(L, L, TOP), plan.files)
        assertEquals(listOf(I, I, TOP), plan.pieces)
        assertEquals(setOf(0, 1), plan.kept)
        assertProbeIsValid(t, plan)
    }

    @Test
    fun theWantedFileIsNeverDemotedByEverWanted() {
        val t = TorrentLayout(100, listOf(100, 100, 100))
        val plan = t.plan(mapOf(2 to TOP), everWanted = setOf(2))
        assertEquals(listOf(I, I, TOP), plan.files)
        assertTrue(plan.kept.isEmpty())
    }

    @Test
    fun padFilesAreNeverKept() {
        val t = TorrentLayout(100, listOf(100, 100, 100), pads = setOf(1))
        val plan = t.plan(mapOf(2 to TOP), everWanted = setOf(1))
        assertEquals(I, plan.files[1])
        assertTrue(plan.kept.isEmpty())
    }

    @Test
    fun emptyWantedFileGetsItsPriorityButNoPieces() {
        val t = TorrentLayout(100, listOf(100, 0, 100))
        val plan = t.plan(mapOf(1 to TOP))
        assertEquals(listOf(I, TOP, I), plan.files)
        assertEquals(listOf(I, I), plan.pieces)
        assertTrue(plan.kept.isEmpty())
    }

    /** The ".parts" rule and the plan's other promises, over many random layouts. */
    @Test
    fun noIgnoredFileEverSharesAWantedPiece() {
        val random = Random(20261213)
        repeat(3000) { round ->
            val pieceLength = listOf(16L, 64L, 100L).random(random)
            val count = random.nextInt(1, 11)
            val pads = HashSet<Int>()
            val sizes = List(count) { i ->
                when {
                    random.nextInt(10) == 0 -> 0L
                    random.nextInt(10) == 0 -> { pads += i; random.nextLong(1, pieceLength) }
                    else -> random.nextLong(1, 3 * pieceLength + 1)
                }
            }
            val candidates = (0 until count).filter { it !in pads }
            if (candidates.isEmpty()) return@repeat
            val t = TorrentLayout(pieceLength, sizes, pads)
            val wanted = LinkedHashMap<Int, Prio>()
            val playing = candidates.random(random)
            if (random.nextBoolean()) {
                candidates.filter { it != playing }.randomOrNull(random)?.let { wanted[it] = TWO }
            }
            wanted[playing] = TOP
            val everWanted = (0 until count + 2).filter { random.nextInt(4) == 0 }.toSet()
            val plan = t.plan(wanted, everWanted)
            val context = "round $round: sizes=$sizes pads=$pads piece=$pieceLength wanted=$wanted ever=$everWanted"

            for (f in 0 until count) {
                if (plan.files[f] != I || sizes[f] <= 0 || f in pads) continue
                val shared = t.filePieces(f)!!.filter { plan.pieces[it] != I }
                assertTrue("IGNORE file $f shares wanted pieces $shared; $context", shared.isEmpty())
            }
            for ((f, priority) in wanted) {
                assertEquals(context, priority, plan.files[f])
                t.filePieces(f)?.forEach { p -> assertTrue(context, plan.pieces[p] >= priority) }
            }
            for (f in plan.kept) {
                assertEquals(context, L, plan.files[f])
                assertTrue(context, f !in wanted && f !in pads && f < count)
            }
            assertProbeIsValid(t, plan)
        }
    }

    private fun assertProbeIsValid(t: TorrentLayout, plan: PriorityPlan<Prio>) {
        if (plan.probe < 0) {
            // Only when every piece of every kept file is wanted anyway
            assertTrue(plan.kept.all { f -> t.filePieces(f)?.all { plan.pieces[it] != I } ?: true })
            return
        }
        assertEquals(I, plan.pieces[plan.probe])
        assertTrue(plan.kept.any { f -> t.filePieces(f)?.contains(plan.probe) == true })
    }
}
