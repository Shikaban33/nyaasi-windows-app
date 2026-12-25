package com.nyaatorrent.torrent

import com.nyaatorrent.data.guessTitle
import io.github.shikaban33.releasepicker.DeviceCaps
import io.github.shikaban33.releasepicker.DolbyVision
import io.github.shikaban33.releasepicker.MAX_NAME_CHARS
import io.github.shikaban33.releasepicker.ReleaseInfo
import io.github.shikaban33.releasepicker.ReleaseParser
import io.github.shikaban33.releasepicker.Resolution
import io.github.shikaban33.releasepicker.SizeVerdict
import io.github.shikaban33.releasepicker.decodableOn
import io.github.shikaban33.releasepicker.fileEpisode
import io.github.shikaban33.releasepicker.isExtraFile
import io.github.shikaban33.releasepicker.sizeVerdict
import io.github.shikaban33.releasepicker.suspiciousName
import kotlin.math.roundToLong

// The app's glue onto the release-picker package (io.github.shikaban33.releasepicker):
// quality chips, safety warnings, batch episode order and "can this device decode it".
// Pure Kotlin, covered by ReleaseChecksTest. The Android side (MediaCodecList) is
// player/DeviceDecoders.kt.

// ── Anime names ──────────────────────────────────────────────────────────────

private const val NOT_GLUED_LEFT = """(?<![\p{L}\p{N}])"""
private const val NOT_GLUED_RIGHT = """(?![\p{L}\p{N}])"""

/** "Show - 05", "Show - 05v2", "Show - 01 ~ 12", "Show - 01-12" (a range is a batch). */
private val DASH_EPISODE = Regex(
    """\s-\s+(\d{1,4})(?:v\d{1,2})?(?:\s*[-~]\s*(\d{1,4})(?:v\d{1,2})?)?$NOT_GLUED_RIGHT""",
)

/**
 * "Show S2 - 05", "Show S2 - 01-12": season 2's episode 5 (or 1-12). The package's parser reads
 * "S2 - 05" as the season range 2-5, a scene form ("S01-05") that anime names don't use with spaces.
 */
private val SEASON_DASH_EPISODE = Regex(
    """$NOT_GLUED_LEFT[sS](\d{1,2})\s+-\s+(\d{1,4})(?:v\d{1,2})?(?:\s*[-~]\s*(\d{1,4})(?:v\d{1,2})?)?$NOT_GLUED_RIGHT""",
)

/** "[05]", "[05v2]". Three digits at most: "[2024]" is a year. */
private val BRACKET_EPISODE = Regex("""\[(\d{1,3})(?:v\d{1,2})?\]""") // Android needs ] escaped

/** "[01-12]", "(01 ~ 24)": a batch. */
private val BRACKET_RANGE = Regex("""[\[(](\d{1,3})\s*[-~]\s*(\d{1,3})[\])]""")

/** Words that make a release a batch whatever numbers it names. */
private val BATCH = Regex("${NOT_GLUED_LEFT}(?:batch|complete)$NOT_GLUED_RIGHT", RegexOption.IGNORE_CASE)

/** Creditless openings and endings: "NCOP", "NCED2", "NC OP", "Creditless", "OP1", "ED02". */
private val CREDITLESS = Regex(
    "$NOT_GLUED_LEFT(?:nc[ ._-]?(?:op|ed)\\d{0,2}|creditless|(?:op|ed)\\d{1,2})(?:v\\d)?$NOT_GLUED_RIGHT",
    RegexOption.IGNORE_CASE,
)

/** Longest episode range taken as a batch ("01-12"); anything wider is not a range. */
private const val MAX_RANGE = 2000

private fun episodeSpan(first: Int, last: Int?): List<Int> =
    if (last != null && last > first && last - first <= MAX_RANGE) (first..last).toList() else listOf(first)

/**
 * The package's parser plus anime naming: "Show - 05", "Show S2 - 05", "[05]", underscores for
 * spaces, "01 ~ 12" ranges and "Batch". Used where the package's parser names no episode; its
 * answer stands otherwise ("S01E05", "E05", "Episode 5", "Season 2 - 05").
 */
object AnimeReleaseParser : ReleaseParser {
    override fun parse(name: String): ReleaseInfo {
        val base = ReleaseInfo.parse(name)
        val text = name.take(MAX_NAME_CHARS).replace('_', ' ')
        val batch = BATCH.containsMatchIn(text)
        val seasonEpisode = if (base.episodes.isEmpty()) SEASON_DASH_EPISODE.find(text) else null
        if (seasonEpisode != null) {
            val season = seasonEpisode.groupValues[1].toInt()
            val episodes = episodeSpan(seasonEpisode.groupValues[2].toInt(), seasonEpisode.groupValues[3].toIntOrNull())
            return base.copy(
                season = season,
                seasons = listOf(season),
                episodes = episodes,
                isPack = batch || episodes.size > 1,
            )
        }
        val episodes = if (base.episodes.isEmpty()) animeEpisodes(text, base.year) else emptyList()
        return when {
            episodes.isNotEmpty() -> base.copy(episodes = episodes, isPack = batch || episodes.size > 1)
            batch && !base.isPack -> base.copy(isPack = true)
            else -> base
        }
    }

    private fun animeEpisodes(text: String, year: Int?): List<Int> {
        DASH_EPISODE.find(text)?.let { m ->
            val first = m.groupValues[1].toInt()
            // "Movie - 2019": a year, not episode 2019
            if (!(m.groupValues[1].length == 4 && first == year)) {
                return episodeSpan(first, m.groupValues[2].toIntOrNull())
            }
        }
        BRACKET_RANGE.find(text)?.let { m ->
            return episodeSpan(m.groupValues[1].toInt(), m.groupValues[2].toInt())
        }
        BRACKET_EPISODE.find(text)?.let { return listOf(it.groupValues[1].toInt()) }
        return emptyList()
    }
}

/** What a release (or file) name says: resolution, codec, episodes... */
fun parseRelease(name: String): ReleaseInfo = AnimeReleaseParser.parse(name)

// ── Quality chips ────────────────────────────────────────────────────────────

/** The result card's quality chips, only those the name names: "1080p", "HEVC", "10-bit", "HDR", "FLAC". */
fun qualityChips(info: ReleaseInfo): List<String> {
    val chips = mutableListOf<String>()
    if (info.resolution != Resolution.UNKNOWN) chips += info.resolution.label
    when (info.codec) {
        "" -> Unit
        "x265" -> chips += "HEVC"
        "x264" -> chips += "AVC"
        else -> chips += info.codec
    }
    if (info.tenBit) chips += "10-bit"
    if (info.dolbyVision != DolbyVision.NONE) chips += "Dolby Vision"
    if (info.hdr10) chips += if (info.hdr == "HDR10+") "HDR10+" else "HDR"
    if (info.audio.isNotEmpty()) chips += info.audio
    return chips
}

// ── Safety ───────────────────────────────────────────────────────────────────

/** An anime episode's runtime, for the size check. */
const val ANIME_EPISODE_MINUTES = 24

private const val MIB = 1024.0 * 1024.0

private val NYAA_SIZE = Regex("""^\s*(\d+(?:\.\d+)?)\s*([KMGT]i?B|B|Bytes?)\s*$""", RegexOption.IGNORE_CASE)

/** Nyaa's size text ("1.4 GiB", "350.2 MiB", "512 Bytes") in bytes; 0 when it can't be read. */
fun parseNyaaSize(text: String): Long {
    val m = NYAA_SIZE.find(text) ?: return 0
    val value = m.groupValues[1].toDoubleOrNull() ?: return 0
    val power = when (m.groupValues[2].uppercase().first()) {
        'K' -> 1
        'M' -> 2
        'G' -> 3
        'T' -> 4
        else -> 0
    }
    var bytes = value
    repeat(power) { bytes *= 1024.0 }
    return bytes.roundToLong()
}

/**
 * How many episodes the release holds, for the size check: 1 for a single episode, the count of a
 * named range ("01-12"), else null (a season pack, a "Batch" of one number, a movie): unknown.
 */
fun episodesInRelease(info: ReleaseInfo): Int? = when {
    info.episodes.isEmpty() -> null
    info.episodes.size == 1 && info.isPack -> null
    else -> info.episodes.size
}

/** The safety check of one search result. */
data class SafetyCheck(
    /** Red-flag words in the name (password, codec, .exe, keygen, crack...). */
    val suspiciousName: Boolean,
    val size: SizeVerdict,
    /** Size per episode in bytes (0 when unknown). */
    val bytesPerEpisode: Long = 0,
    val resolution: Resolution = Resolution.UNKNOWN,
) {
    /** Watch and Download ask first. */
    val flagged: Boolean get() = suspiciousName || size == SizeVerdict.FAKE || size == SizeVerdict.TOO_SMALL
}

/**
 * Checks a result's name and its size ([sizeText] as Nyaa gives it) against an anime episode's
 * runtime. The size is judged only for a single episode or a counted range; otherwise UNKNOWN.
 * The show's title ([guessTitle]) is taken out of the name first, so a show called "Crack" isn't flagged.
 */
fun safetyCheck(name: String, sizeText: String, info: ReleaseInfo = parseRelease(name)): SafetyCheck {
    val title = guessTitle(name).takeIf { it.isNotBlank() && it != name }
    val suspicious = suspiciousName(name, listOfNotNull(title))
    val bytes = parseNyaaSize(sizeText)
    val count = episodesInRelease(info)
    val verdict = sizeVerdict(
        sizeBytes = bytes,
        r = info.resolution,
        runtimeMin = ANIME_EPISODE_MINUTES,
        isMovie = false,
        episodesInPack = count,
    )
    val perEpisode = if (bytes > 0 && count != null) bytes / maxOf(1, count) else 0L
    return SafetyCheck(suspicious, verdict, perEpisode, info.resolution)
}

/** A warning badge on the result card. [danger]: red, else amber. */
data class SafetyBadge(val text: String, val danger: Boolean)

fun safetyBadges(check: SafetyCheck): List<SafetyBadge> = buildList {
    if (check.suspiciousName) add(SafetyBadge("Suspicious name", danger = true))
    when (check.size) {
        SizeVerdict.FAKE -> add(SafetyBadge("Likely fake: too small", danger = true))
        SizeVerdict.TOO_SMALL -> add(SafetyBadge("Unusually small", danger = false))
        else -> Unit
    }
}

private fun resolutionWords(r: Resolution): String = if (r == Resolution.UNKNOWN) "an" else "a ${r.label}"

/** Why a result is flagged, one sentence each (the confirmation dialog). Empty when it isn't. */
fun safetyReasons(check: SafetyCheck): List<String> = buildList {
    if (check.suspiciousName) {
        add(
            "Its name has words that fake uploads and malware use (a password, a codec, " +
                "an .exe, a keygen or a crack).",
        )
    }
    val mb = (check.bytesPerEpisode / MIB).roundToLong()
    val what = "${resolutionWords(check.resolution)} episode (about $ANIME_EPISODE_MINUTES min)"
    when (check.size) {
        SizeVerdict.FAKE ->
            add("About $mb MB per episode is far too small for $what: it is likely a fake or not a video.")
        SizeVerdict.TOO_SMALL ->
            add("About $mb MB per episode is small for $what: the picture may be poor, or it isn't what its name says.")
        else -> Unit
    }
}

// ── Can this device decode it? ───────────────────────────────────────────────

/**
 * What this device has no hardware decoder for ("1080p 10-bit HEVC (x265)"), or null when
 * [decodableOn] says it decodes ([caps] from player/DeviceDecoders.kt).
 */
fun undecodableReason(info: ReleaseInfo, caps: DeviceCaps): String? {
    if (decodableOn(info, caps)) return null
    val format = when {
        info.dolbyVision == DolbyVision.ONLY && !caps.dolbyVision -> "Dolby Vision (with no HDR fallback)"
        info.codec == "x265" && !caps.hevc -> "HEVC (x265)"
        info.codec == "x265" -> if (info.tenBit) "10-bit HEVC (x265)" else "HDR HEVC (x265)"
        info.codec == "x264" -> "10-bit H.264 (Hi10P)"
        info.codec.isNotEmpty() -> info.codec
        else -> "this video format"
    }
    return if (info.resolution == Resolution.UNKNOWN) format else "${info.resolution.label} $format"
}

/**
 * The warning before Watch. [vlc]: the VLC player (Settings) decodes in software what the
 * hardware can't, so the video plays but may stutter; Android's own player may not play it at all.
 */
fun decodeWarning(format: String, vlc: Boolean): String =
    if (vlc) {
        "This device has no hardware decoder for $format. VLC will decode it in software instead: " +
            "it should play, but it may stutter or drain the battery, more so on TV boxes and older phones."
    } else {
        "This device has no hardware decoder for $format, so Android's player (Settings → Video player) " +
            "may not play it at all. The VLC player can decode it in software, or pick a release marked AVC/x264."
    }

// ── Warnings before Watch / Download ─────────────────────────────────────────

/** What to tell the user before Watch or Download. Empty: go ahead without asking. */
data class ReleaseWarnings(val safety: List<String>, val decode: String?) {
    val isEmpty: Boolean get() = safety.isEmpty() && decode == null
}

/**
 * The warnings for one result. [caps] null: no decode check (Download). [safetyAccepted] /
 * [decodeAccepted]: the user already said "anyway" for this release in this session.
 */
fun releaseWarnings(
    name: String,
    sizeText: String,
    caps: DeviceCaps?,
    vlc: Boolean,
    safetyAccepted: Boolean = false,
    decodeAccepted: Boolean = false,
): ReleaseWarnings = releaseWarnings(releaseFacts(name, sizeText), caps, vlc, safetyAccepted, decodeAccepted)

/** As above, from a result's [facts] worked out earlier (no parsing again). */
fun releaseWarnings(
    facts: ReleaseFacts,
    caps: DeviceCaps?,
    vlc: Boolean,
    safetyAccepted: Boolean = false,
    decodeAccepted: Boolean = false,
): ReleaseWarnings {
    val safety = if (safetyAccepted) emptyList() else safetyReasons(facts.safety)
    val decode = if (caps == null || decodeAccepted) null else undecodableReason(facts.info, caps)?.let { decodeWarning(it, vlc) }
    return ReleaseWarnings(safety, decode)
}

// ── Once per result ──────────────────────────────────────────────────────────

/**
 * What one search result's name and size say, worked out once ([releaseFacts]): the parse, the
 * safety check, and what the result card shows of them. Parsing is regex-heavy, so the card,
 * the Watch / Download warnings and the list all share this instead of parsing again.
 */
class ReleaseFacts(val info: ReleaseInfo, val safety: SafetyCheck) {
    /** The card's quality chips ([qualityChips]). */
    val chips: List<String> = qualityChips(info)

    /** The card's warning badges ([safetyBadges]). */
    val badges: List<SafetyBadge> = safetyBadges(safety)
}

/** [ReleaseFacts] of a result named [name], [sizeText] as Nyaa gives it. Pure; any thread. */
fun releaseFacts(name: String, sizeText: String): ReleaseFacts {
    val info = parseRelease(name)
    return ReleaseFacts(info, safetyCheck(name, sizeText, info))
}

// ── Batch episode files ──────────────────────────────────────────────────────

/** Season and episode of a file in a torrent; episode null for creditless OP/ED and unnumbered files. */
data class EpisodeNumber(val season: Int?, val episode: Int?)

/** [path]'s season and episode (the package's fileEpisode with anime naming; "NCOP"/"NCED" have none). */
fun episodeNumberOf(path: String): EpisodeNumber {
    val name = path.substringAfterLast('/').substringAfterLast('\\')
    if (CREDITLESS.containsMatchIn(name.replace('_', ' '))) return EpisodeNumber(null, null)
    val (season, episodes) = fileEpisode(path, AnimeReleaseParser)
    return EpisodeNumber(season, episodes.firstOrNull())
}

private fun folderOf(path: String): String {
    val p = path.replace('\\', '/')
    return if ('/' in p) p.substringBeforeLast('/').lowercase() else ""
}

/** "sample.mkv", "[Group] Show - 01 Sample.mkv": a preview clip, never worth listing. */
private val SAMPLE_NAME = Regex("""(?i)(^|[^\p{L}\p{N}])sample([^\p{L}\p{N}]|$)""")

private fun isSample(path: String): Boolean =
    SAMPLE_NAME.containsMatchIn(path.replace('\\', '/').substringAfterLast('/'))

/** Numbered episodes by season, folder and episode number, then the unnumbered ones by path. */
private fun inPlayingOrder(files: List<VideoFile>): List<VideoFile> {
    val byPath = files.sortedBy { it.path.lowercase() }
    val numbers = byPath.associateWith { episodeNumberOf(it.path) }
    val (numbered, other) = byPath.partition { numbers.getValue(it).episode != null }
    val ordered = numbered.sortedWith(
        compareBy<VideoFile>(
            { numbers.getValue(it).season ?: 0 },
            { folderOf(it.path) },
            { numbers.getValue(it).episode },
        ),
    )
    return ordered + other
}

/**
 * A torrent's videos in playing order: the episodes (numbered ones by season, folder and episode
 * number, then the unnumbered ones such as creditless OP/ED, by path), then the files in extras
 * folders (Extras, Bonus, Featurettes...: release-picker's isExtraFile; anime BD batches often
 * keep OVAs and specials there) in the same order, so they stay playable. Samples are left out, unless that leaves nothing. Ties keep the path order
 * (ignoring case).
 */
fun orderEpisodes(files: List<VideoFile>): List<VideoFile> {
    val listed = files.filterNot { isSample(it.path) }.ifEmpty { files }
    val (extras, episodes) = listed.partition { isExtraFile(it.path) }
    return inPlayingOrder(episodes) + inPlayingOrder(extras)
}
