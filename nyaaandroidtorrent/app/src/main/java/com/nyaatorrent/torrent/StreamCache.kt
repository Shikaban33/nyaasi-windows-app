package com.nyaatorrent.torrent

import android.system.Os
import java.io.File

/**
 * Watched episodes kept on disk so rewatching starts instantly (even with no
 * peers). Oldest entries are deleted first once the cache is over its limit.
 *
 * Entries are the torrent-engine library's `<infohash>.go` folders (and, from
 * before it, libtorrent's torrent folders and `.<hash>.parts` files).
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

    /** Info hashes whose data is still in [dir] (the library's `<infohash>.go` folders). */
    fun cachedKeys(dir: File): Set<String> =
        entries(dir).mapNotNull { goCacheEntryKey(it.name) }.toSet()

    /**
     * Trim the saved .torrent files in [metaDir] (the torrent-engine library's
     * `meta` folder, outside the stream cache): files not written for
     * [maxAgeMs], then the oldest beyond [maxBytes], except those of [keepKeys]
     * (torrents still cached: reopening them needs no metadata fetch).
     */
    fun trimMetadata(
        metaDir: File,
        maxBytes: Long = METADATA_MAX_BYTES,
        maxAgeMs: Long = METADATA_MAX_AGE_MS,
        keepKeys: Set<String> = emptySet(),
    ) {
        val files = metaDir.listFiles()?.filter { it.isFile }.orEmpty()
        if (files.isEmpty()) return
        val doomed = metadataToDelete(
            files.map { MetadataFile(it.name, it.length(), it.lastModified()) },
            nowMs = System.currentTimeMillis(),
            maxBytes = maxBytes,
            maxAgeMs = maxAgeMs,
            keepKeys = keepKeys,
        )
        files.filter { it.name in doomed }.forEach { it.delete() }
    }

    /** Saved metadata kept at most this big in all (a .torrent is a few KB to a few MB). */
    const val METADATA_MAX_BYTES = 64L shl 20

    /** Saved metadata not used (written) for this long is deleted. */
    const val METADATA_MAX_AGE_MS = 60L * 24 * 60 * 60 * 1000
}

// ── Pure helpers (unit-tested in StreamCacheTest) ────────────────────────────

/** A saved metadata file, as plain values for [metadataToDelete]. */
internal data class MetadataFile(val name: String, val size: Long, val modifiedMs: Long)

/** The info hash of a torrent-engine cache entry (`<infohash>.go`), lower case; null for anything else. */
internal fun goCacheEntryKey(name: String): String? {
    if (!name.endsWith(".go", ignoreCase = true)) return null
    val hash = name.dropLast(3).lowercase()
    return hash.takeIf { it.length == 40 && it.all { c -> c in '0'..'9' || c in 'a'..'f' } }
}

/**
 * Which saved metadata files to delete: files older than [maxAgeMs], then the
 * oldest ones until the rest fit [maxBytes]. A `<key>.torrent` whose key (any
 * case) is in [keepKeys] is never deleted (and still counts towards the size).
 */
internal fun metadataToDelete(
    files: List<MetadataFile>,
    nowMs: Long,
    maxBytes: Long,
    maxAgeMs: Long,
    keepKeys: Set<String> = emptySet(),
): Set<String> {
    val keep = keepKeys.map { it.lowercase() }.toSet()
    val doomed = HashSet<String>()
    var total = 0L
    for (f in files.sortedByDescending { it.modifiedMs }) {
        val size = f.size.coerceAtLeast(0)
        when {
            f.name.substringBeforeLast('.').lowercase() in keep -> total += size
            nowMs - f.modifiedMs > maxAgeMs -> doomed += f.name
            total + size > maxBytes -> doomed += f.name
            else -> total += size
        }
    }
    return doomed
}
