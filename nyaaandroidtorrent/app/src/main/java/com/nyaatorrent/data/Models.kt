package com.nyaatorrent.data

import io.github.shikaban33.releasepicker.infoHashOf
import kotlinx.serialization.Serializable

/** One torrent from a Nyaa.si search. */
@Serializable
data class SearchResult(
    val name: String,
    val category: String = "",
    val size: String = "",
    val seeders: Int = 0,
    val leechers: Int = 0,
    val downloads: Int = 0,
    val date: String = "",
    val magnet: String,
    val url: String = "",
    val trusted: Boolean = false,
    val remake: Boolean = false,
) {
    /**
     * [torrentKey] of the magnet, worked out once: lists read it for every card on every
     * recomposition (item keys, favorites, expanded state). Delegated: never serialized.
     */
    val key: String by lazy { torrentKey(magnet) }
}

/** Nyaa.si categories and subcategories (id 0 = all of them). */
object Categories {
    val all: LinkedHashMap<String, Int> = linkedMapOf(
        "All categories" to 0,
        "Anime" to 1,
        "Audio" to 2,
        "Literature" to 3,
        "Live Action" to 4,
        "Pictures" to 5,
        "Software" to 6,
    )

    private val subcategories: Map<Int, LinkedHashMap<String, Int>> = mapOf(
        1 to linkedMapOf(
            "Anime Music Video" to 1,
            "English-translated" to 2,
            "Non-English-translated" to 3,
            "Raw" to 4,
        ),
        2 to linkedMapOf("Lossless" to 1, "Lossy" to 2),
        3 to linkedMapOf("English-translated" to 1, "Non-English-translated" to 2, "Raw" to 3),
        4 to linkedMapOf(
            "English-translated" to 1,
            "Idol/Promotional Video" to 2,
            "Non-English-translated" to 3,
            "Raw" to 4,
        ),
        5 to linkedMapOf("Graphics" to 1, "Photos" to 2),
        6 to linkedMapOf("Applications" to 1, "Games" to 2),
    )

    const val ALL_SUBCATEGORIES = "All"

    fun subcategoryNames(category: String): List<String> =
        listOf(ALL_SUBCATEGORIES) + subcategories[all[category] ?: 0].orEmpty().keys

    /** Nyaa's "c" parameter, e.g. "1_2" for English-translated anime. */
    fun code(category: String, subcategory: String): String {
        val id = all[category] ?: 0
        val sub = subcategories[id]?.get(subcategory) ?: 0
        return "${id}_$sub"
    }
}

enum class SortOption(val label: String, val param: String) {
    SEEDERS("Seeders", "seeders"),
    DATE("Newest", "id"),
    SIZE("Size", "size"),
    DOWNLOADS("Downloads", "downloads"),
}

enum class SearchFilter(val label: String, val param: Int) {
    NONE("No filter", 0),
    NO_REMAKES("No remakes", 1),
    TRUSTED("Trusted only", 2),
}

private val BTIH = Regex("urn:btih:([^&]+)", RegexOption.IGNORE_CASE)
/** A v2 info hash (64 hex): safe to use in file names. */
private val V2_INFO_HASH = Regex("[0-9a-f]{64}")

/**
 * The info hash of a magnet link: identifies a torrent everywhere. A v1 hash is
 * release-picker's [infoHashOf] (lower-case 40-hex, a base32 one converted), the
 * form libtorrent and the torrent-engine name the torrent by (its `<infohash>.go`
 * cache folder, its saved metadata). Used in file names, so anything else (a
 * malformed link) becomes a hash of it.
 */
fun torrentKey(magnet: String): String {
    infoHashOf(magnet)?.let { return it }
    val hash = BTIH.find(magnet)?.groupValues?.get(1)?.lowercase()
    if (hash != null && V2_INFO_HASH.matches(hash)) return hash
    val digest = java.security.MessageDigest.getInstance("SHA-1").digest(magnet.toByteArray())
    return digest.joinToString("") { "%02x".format(it) }
}

val EXTRA_TRACKERS = listOf(
    "http://nyaa.tracker.wf:7777/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://explodie.org:6969/announce",
)

fun buildMagnet(infoHash: String, name: String): String {
    val dn = java.net.URLEncoder.encode(name, "UTF-8")
    val trackers = EXTRA_TRACKERS.joinToString("") {
        "&tr=" + java.net.URLEncoder.encode(it, "UTF-8")
    }
    return "magnet:?xt=urn:btih:$infoHash&dn=$dn$trackers"
}

val VIDEO_EXTENSIONS = setOf("mkv", "mp4", "m4v", "avi", "webm", "mov", "ts", "wmv", "flv")

fun isVideoName(name: String): Boolean =
    name.substringAfterLast('.', "").lowercase() in VIDEO_EXTENSIONS

private val BRACKETED = Regex("""\[[^\]]*]""")
private val TECH_PARENS = Regex(
    """\([^)]*\b(\d{3,4}p|x26[45]|h\.?26[45]|hevc|avc|aac|flac|bd|web(-?dl|rip)?|10.?bit)\b[^)]*\)""",
    RegexOption.IGNORE_CASE,
)
private val SPACES = Regex("""\s+""")

/**
 * A short episode name for lists: "[Erai-raws] Show - 03 [1080p][ABCD1234].mkv"
 * becomes "Show - 03". Falls back to the file name without its extension.
 */
fun episodeLabel(fileName: String): String {
    val stem = fileName.substringAfterLast('/').substringAfterLast('\\').substringBeforeLast('.')
    var text = stem.replace(BRACKETED, " ").replace(TECH_PARENS, " ")
    if (' ' !in text.trim()) text = text.replace('_', ' ').replace('.', ' ')
    return text.replace(SPACES, " ").trim(' ', '-', '_', '.').ifEmpty { stem }
}
