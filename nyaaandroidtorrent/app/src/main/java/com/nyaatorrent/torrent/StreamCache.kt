package com.nyaatorrent.torrent

import android.system.Os
import java.io.File

/**
 * Watched episodes kept on disk so rewatching starts instantly (even with no
 * peers). Oldest entries are deleted first once the cache is over its limit.
 */
object StreamCache {
    private fun entries(dir: File): List<File> =
        dir.listFiles()?.filter { it.name != StreamSession.METADATA_DIR }.orEmpty()

    /** Bytes really used on disk: streamed files are sparse (only watched parts exist). */
    private fun allocatedSize(file: File): Long =
        runCatching { Os.stat(file.path).st_blocks * 512 }.getOrDefault(file.length())

    private fun entrySize(entry: File): Long =
        if (entry.isDirectory) entry.walkTopDown().filter { it.isFile }.sumOf(::allocatedSize)
        else allocatedSize(entry)

    fun usage(dir: File): Long = entries(dir).sumOf(::entrySize)

    /** Mark an entry as just watched (it is deleted last). */
    fun markUsed(dir: File, name: String) {
        File(dir, name).takeIf { it.exists() }?.setLastModified(System.currentTimeMillis())
    }

    /** Delete the oldest entries until the cache fits [limitBytes]; [keep] is never deleted. */
    fun prune(dir: File, limitBytes: Long, keep: Set<String> = emptySet()) {
        var total = 0L
        for (entry in entries(dir).sortedByDescending { it.lastModified() }) {
            if (entry.name in keep) continue
            val size = entrySize(entry)
            if (limitBytes > 0 && total + size <= limitBytes) {
                total += size
            } else {
                entry.deleteRecursively()
            }
        }
        if (keep.isEmpty() && entries(dir).isEmpty()) {
            File(dir, StreamSession.METADATA_DIR).deleteRecursively()
        }
    }
}
