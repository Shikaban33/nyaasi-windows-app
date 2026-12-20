package com.nyaatorrent.torrent

/**
 * Test stand-in for libtorrent's priority enum (org.libtorrent4j.Priority,
 * which can't be used here: libtorrent4j needs its native library). Same
 * order: IGNORE, LOW, TWO..SIX, TOP_PRIORITY.
 */
internal enum class Prio { IGNORE, LOW, TWO, THREE, FOUR, FIVE, SIX, TOP }

/**
 * A torrent's file layout without libtorrent: files laid end to end, cut into
 * [pieceLength]-byte pieces, the way a v1 torrent maps files to pieces
 * (libtorrent's TorrentInfo.mapFile and FileStorage.fileIndexAtPiece). Feeds
 * [planPriorities] the same answers StreamSession gets from libtorrent.
 */
internal class TorrentLayout(
    val pieceLength: Long,
    val sizes: List<Long>,
    /** Pad files (BEP 47): never written to disk, skipped like StreamSession.filesTouching does. */
    val pads: Set<Int> = emptySet(),
) {
    val numFiles: Int get() = sizes.size
    val offsets: List<Long> = sizes.runningFold(0L) { acc, s -> acc + s }.dropLast(1)
    val totalSize: Long = sizes.sum()
    val numPieces: Int = ((totalSize + pieceLength - 1) / pieceLength).toInt()

    /** First..last piece of file [index], null for an empty file (StreamSession.filePieces). */
    fun filePieces(index: Int): IntRange? {
        val size = sizes[index]
        if (size <= 0) return null
        val first = (offsets[index] / pieceLength).toInt()
        val last = ((offsets[index] + size - 1) / pieceLength).toInt()
        return first..last
    }

    /** Files holding any byte of [pieces], pad and empty files skipped (StreamSession.filesTouching). */
    fun filesTouching(pieces: Collection<Int>): Set<Int> {
        val out = HashSet<Int>()
        for (p in pieces) {
            val from = p * pieceLength
            val to = from + pieceLength
            for (f in sizes.indices) {
                if (sizes[f] <= 0 || f in pads) continue
                if (offsets[f] < to && offsets[f] + sizes[f] > from) out += f
            }
        }
        return out
    }

    /** StreamSession's plan for [wanted] (file -> priority, preloaded episode first, then the playing one). */
    fun plan(wanted: Map<Int, Prio>, everWanted: Set<Int> = emptySet()): PriorityPlan<Prio> =
        planPriorities(
            numFiles = numFiles,
            numPieces = numPieces,
            wanted = wanted,
            everWanted = everWanted,
            ignore = Prio.IGNORE,
            low = Prio.LOW,
            filePieces = { filePieces(it) },
            filesTouching = { filesTouching(it) },
            isPadFile = { it in pads },
        )
}
