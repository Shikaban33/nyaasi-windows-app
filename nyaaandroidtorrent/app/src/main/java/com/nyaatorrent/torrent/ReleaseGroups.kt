package com.nyaatorrent.torrent

import com.nyaatorrent.data.SearchResult
import com.nyaatorrent.data.SortOption
import io.github.shikaban33.releasepicker.AnimeReleaseParser
import io.github.shikaban33.releasepicker.groupReleases

// Search results by release group, the same release in several qualities merged into one card.
// Grouping, merging, order and the variant labels are release-picker's (groupReleases); this file
// maps them onto the app's results and holds the Search page's grouping state (chip filter,
// collapsed and hidden groups, chosen variants) as pure functions. Covered by ReleaseGroupsTest.

/** The key of the bucket of names with no group. Package keys are letters and digits only, so it can't clash. */
const val UNKNOWN_GROUP_KEY = "?unknown"
const val UNKNOWN_GROUP_NAME = "Unknown"

/** TV: cards listed per group before a "Show N more" row (keeps D-pad travel between groups short). */
const val TV_CARDS_PER_GROUP = 3

/** A new search opens its top groups until about this many cards show (the top group always). */
const val DEFAULT_OPEN_CARDS = 12

/** Chips in the group row before "More…". */
const val CHIPS_SHOWN = 8

/** One release in its qualities: [variants] most seeders first, `labels[i]` the pill text of `variants[i]`. */
class ReleaseCard(val id: String, val variants: List<SearchResult>, val labels: List<String>) {
    val best: SearchResult get() = variants.first()

    /** One name per release for the cover and the AniList lookup: switching variants doesn't look it up again. */
    val coverName: String get() = best.name

    fun variant(resultKey: String?): SearchResult? =
        if (resultKey == null) null else variants.firstOrNull { it.key == resultKey }

    operator fun contains(resultKey: String): Boolean = variants.any { it.key == resultKey }
}

/** One release group's cards; [key] is release-picker's ReleaseGroup.key, or [UNKNOWN_GROUP_KEY]. */
class ResultGroup(val key: String, val name: String, val cards: List<ReleaseCard>) {
    val isUnknown: Boolean get() = key == UNKNOWN_GROUP_KEY

    /** Torrents in the group (every variant of every card): the chip's count. */
    val size: Int = cards.sumOf { it.variants.size }

    /** All its torrents' seeders and leechers: what the header shows and the groups are ordered by. */
    val seeders: Int = cards.sumOf { c -> c.variants.sumOf { maxOf(0, it.seeders) } }
    val leechers: Int = cards.sumOf { c -> c.variants.sumOf { maxOf(0, it.leechers) } }
}

/**
 * [results] grouped by release-picker's groupReleases (cards and variants by seeders then
 * leechers; the same torrent once). Groups go by the total their header shows: all their
 * torrents' seeders, then leechers (not their best card: a group posting three qualities splits
 * its seeders and would sink), Unknown always last. [sort] other than Seeders orders the cards
 * inside each group as Nyaa listed them (a card where its first variant was); groups keep their
 * order whatever the sort.
 */
fun groupResults(results: List<SearchResult>, sort: SortOption = SortOption.SEEDERS): List<ResultGroup> {
    val listed = HashMap<String, Int>()
    results.forEachIndexed { i, r -> listed.putIfAbsent(r.key, i) }
    return groupReleases(
        results,
        name = { it.name },
        seeders = { it.seeders },
        leechers = { it.leechers },
        key = { it.key },
        parser = AnimeReleaseParser,
    ).map { g ->
        val group = g.group
        val cards = g.variants.map { v ->
            // A grouped card's key holds its group's key: unique. Names with no group are never merged.
            val id = if (group != null) "r:" + v.key else "u:" + v.best.key
            ReleaseCard(id, v.members, distinctLabels(v.members, v.labels))
        }
        val ordered = if (sort == SortOption.SEEDERS) {
            cards
        } else {
            cards.sortedBy { card -> card.variants.minOf { listed[it.key] ?: Int.MAX_VALUE } }
        }
        ResultGroup(group?.key ?: UNKNOWN_GROUP_KEY, group?.name ?: UNKNOWN_GROUP_NAME, ordered)
    }.sortedWith(compareBy<ResultGroup>({ it.isUnknown }, { -it.seeders }, { -it.leechers })) // stable
}

/** The package's labels, made tellable apart: an empty one becomes the size, equal ones get the size added. */
internal fun distinctLabels(variants: List<SearchResult>, labels: List<String>): List<String> {
    val base = variants.mapIndexed { i, r ->
        labels.getOrElse(i) { "" }.ifEmpty { r.size.ifEmpty { "Option ${i + 1}" } }
    }
    val sized = base.mapIndexed { i, label ->
        val size = variants[i].size
        if (base.count { it == label } > 1 && size.isNotEmpty() && label != size) "$label · $size" else label
    }
    return sized.mapIndexed { i, label -> if (sized.count { it == label } > 1) "$label · #${i + 1}" else label }
}

// ── The Search page's grouping state (kept in the ViewModel, reset by every search) ──

data class GroupingUi(
    /** Chips picked (group keys); empty: All. */
    val filter: Set<String> = emptySet(),
    val collapsed: Set<String> = emptySet(),
    /** TV: groups listing every card, past [TV_CARDS_PER_GROUP]. */
    val showAll: Set<String> = emptySet(),
    /** Card id -> the chosen variant's result key; absent: [selectedVariant]'s default. */
    val variants: Map<String, String> = emptyMap(),
    /** Hidden groups shown anyway, for this search. */
    val showHidden: Boolean = false,
    /** The chip row lists every group, not only the first [CHIPS_SHOWN]. */
    val allChips: Boolean = false,
)

/** A new search's state: the top groups open until about [openCards] cards show (the first always); hidden ones closed. */
fun initialGroupingUi(groups: List<ResultGroup>, hidden: Set<String>, openCards: Int = DEFAULT_OPEN_CARDS): GroupingUi {
    val collapsed = HashSet<String>()
    var shown = 0
    for (g in groups) {
        if (g.key in hidden || shown >= openCards) {
            collapsed += g.key
        } else {
            shown += g.cards.size
        }
    }
    return GroupingUi(collapsed = collapsed)
}

/** The groups on the page: not hidden (unless shown for this search), and picked by the chips if any are. */
fun visibleGroups(groups: List<ResultGroup>, hidden: Set<String>, ui: GroupingUi): List<ResultGroup> =
    chipGroups(groups, hidden, ui).filter { ui.filter.isEmpty() || it.key in ui.filter }

/** The groups that get a chip: every group not hidden (unless shown for this search). */
fun chipGroups(groups: List<ResultGroup>, hidden: Set<String>, ui: GroupingUi): List<ResultGroup> =
    groups.filter { ui.showHidden || it.key !in hidden }

/**
 * "Hidden groups: show / hide again". Hiding them again drops them from the chip filter too:
 * a filter on a group no longer listed would show nothing, with no chip picked.
 */
fun toggleShowHidden(ui: GroupingUi, hidden: Set<String>): GroupingUi =
    if (ui.showHidden) ui.copy(showHidden = false, filter = ui.filter - hidden) else ui.copy(showHidden = true)

/**
 * A chip pressed: [key] null is "All". [multi] (phone) toggles the group in the filter; single
 * (TV) picks only it, or All again when it was already the one picked. A picked group opens.
 */
fun selectChip(ui: GroupingUi, key: String?, multi: Boolean): GroupingUi {
    if (key == null) return ui.copy(filter = emptySet())
    return when {
        multi && key in ui.filter -> ui.copy(filter = ui.filter - key)
        multi -> ui.copy(filter = ui.filter + key, collapsed = ui.collapsed - key)
        ui.filter == setOf(key) -> ui.copy(filter = emptySet())
        else -> ui.copy(filter = setOf(key), collapsed = ui.collapsed - key)
    }
}

/** The variant a card shows: the one picked, else one with watch progress, else a favorite, else the best. */
fun selectedVariant(
    card: ReleaseCard,
    ui: GroupingUi,
    progressKeys: Set<String>,
    favoriteKeys: Set<String>,
): SearchResult =
    card.variant(ui.variants[card.id])
        ?: card.variants.firstOrNull { it.key in progressKeys }
        ?: card.variants.firstOrNull { it.key in favoriteKeys }
        ?: card.best

/**
 * [ui] with the result [resultKey] visible and chosen (back from the player): its group shown,
 * open and past the TV cap if needed, a chip filter that hides it cleared, its variant picked.
 * Null when no group holds it.
 */
fun revealResult(groups: List<ResultGroup>, hidden: Set<String>, ui: GroupingUi, resultKey: String): GroupingUi? {
    for (g in groups) {
        val index = g.cards.indexOfFirst { resultKey in it }
        if (index < 0) continue
        return ui.copy(
            filter = if (ui.filter.isEmpty() || g.key in ui.filter) ui.filter else emptySet(),
            collapsed = ui.collapsed - g.key,
            showAll = if (index >= TV_CARDS_PER_GROUP) ui.showAll + g.key else ui.showAll,
            variants = ui.variants + (g.cards[index].id to resultKey),
            showHidden = ui.showHidden || g.key in hidden,
        )
    }
    return null
}

// ── The list's rows ──────────────────────────────────────────────────────────

/** One row of the grouped list; [key] is its LazyColumn key (unique across the list). */
sealed interface GroupRow {
    val key: String
}

class HeaderRow(val group: ResultGroup, val collapsed: Boolean, val hidden: Boolean) : GroupRow {
    override val key: String get() = "h:" + group.key
}

class CardRow(val group: ResultGroup, val card: ReleaseCard) : GroupRow {
    override val key: String get() = "c:" + card.id
}

/** TV: "Show [more] more from <group>". */
class MoreRow(val group: ResultGroup, val more: Int) : GroupRow {
    override val key: String get() = "m:" + group.key
}

/** "Hidden groups (n)": [showing] while they are shown for this search. */
class HiddenRow(val count: Int, val showing: Boolean) : GroupRow {
    override val key: String get() = "hidden-groups"
}

/**
 * The grouped list: per visible group a header (every group: a card without one reads as part of
 * the group above), its cards unless collapsed (TV: [TV_CARDS_PER_GROUP], then a
 * [MoreRow]), and a [HiddenRow] last when groups are hidden.
 */
fun groupRows(groups: List<ResultGroup>, hidden: Set<String>, ui: GroupingUi, isTv: Boolean): List<GroupRow> {
    val rows = mutableListOf<GroupRow>()
    for (g in visibleGroups(groups, hidden, ui)) {
        val collapsed = g.key in ui.collapsed
        rows += HeaderRow(g, collapsed, g.key in hidden)
        if (collapsed) continue
        val cap = if (isTv && g.key !in ui.showAll) TV_CARDS_PER_GROUP else Int.MAX_VALUE
        g.cards.take(cap).forEach { rows += CardRow(g, it) }
        if (g.cards.size > cap) rows += MoreRow(g, g.cards.size - cap)
    }
    val hiddenCount = groups.count { it.key in hidden }
    if (hiddenCount > 0) rows += HiddenRow(hiddenCount, ui.showHidden)
    return rows
}
