package com.nyaatorrent.torrent

import com.nyaatorrent.data.SearchResult
import com.nyaatorrent.data.SortOption
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ReleaseGroups.kt: the app's mapping onto release-picker's groupReleases and the Search page's
 * grouping state. Guards: the no-group bucket ("Unknown") last whatever its seeders, the same
 * torrent listed once, the sort option ordering cards only inside a group, hidden groups leaving
 * the list (and a footer to show them; hiding them again clears a chip filter on them), the default variant (watched, then favorite, then best),
 * and the return from the player making the watched card visible. The package tests its own rules.
 */
class ReleaseGroupsTest {
    private fun r(name: String, seeders: Int, hash: Int, size: String = "1.4 GiB") = SearchResult(
        name = name, size = size, seeders = seeders, magnet = "magnet:?xt=urn:btih:" + "%040x".format(hash),
    )

    private val sp1080 = r("[SubsPlease] Frieren - 28 (1080p).mkv", seeders = 500, hash = 1)
    private val sp720 = r("[SubsPlease] Frieren - 28 (720p).mkv", seeders = 400, hash = 2, size = "700 MiB")
    private val erai = r("[Erai-raws] Frieren - 28 [1080p][Multiple Subtitle]", seeders = 800, hash = 3)
    private val unnamed = r("Frieren episode 28 upload", seeders = 2000, hash = 4)
    private val results = listOf(sp1080, erai, sp720, unnamed, sp720.copy(name = sp720.name)) // the last: same torrent

    private val groups = groupResults(results)

    @Test
    fun resultsAreGroupedByThePackageWithUnknownLast() {
        // SubsPlease (900 in all) before Erai-raws, whose one torrent (800) beats SubsPlease's best (500)
        assertEquals(listOf("subsplease", "erairaws", UNKNOWN_GROUP_KEY), groups.map { it.key })
        assertEquals(UNKNOWN_GROUP_NAME, groups.last().name)
        val subsPlease = groups[0]
        assertEquals(1, subsPlease.cards.size)
        assertEquals(listOf(sp1080, sp720), subsPlease.cards[0].variants) // merged, duplicate dropped
        assertEquals(listOf("1080p", "720p"), subsPlease.cards[0].labels)
        assertEquals(2, subsPlease.size)
        assertEquals(900, subsPlease.seeders)
    }

    @Test
    fun sortOrdersCardsInsideAGroupOnly() {
        val newer = r("[SubsPlease] Frieren - 28 (1080p).mkv", seeders = 100, hash = 10)
        val older = r("[SubsPlease] Frieren - 27 (1080p).mkv", seeders = 900, hash = 11)
        val listed = listOf(newer, older, erai) // as Nyaa listed them, newest first
        val bySeeders = groupResults(listed, SortOption.SEEDERS)
        val byDate = groupResults(listed, SortOption.DATE)
        assertEquals(listOf(older, newer), bySeeders.first { it.key == "subsplease" }.cards.map { it.best })
        assertEquals(listOf(newer, older), byDate.first { it.key == "subsplease" }.cards.map { it.best })
        // Groups keep the package's order whatever the sort
        assertEquals(bySeeders.map { it.key }, byDate.map { it.key })
    }

    @Test
    fun hiddenGroupsLeaveTheListForAFooter() {
        val hidden = setOf("erairaws")
        val rows = groupRows(groups, hidden, GroupingUi(), isTv = false)
        assertTrue(rows.none { it is HeaderRow && it.group.key == "erairaws" || it is CardRow && it.group.key == "erairaws" })
        assertEquals(HiddenRow(1, false).key, rows.last().key)
        assertEquals(1, (rows.last() as HiddenRow).count)
        // Shown for this search: back in its place, marked hidden (TV keeps every header)
        val shown = groupRows(groups, hidden, GroupingUi(showHidden = true), isTv = true)
        val header = shown.filterIsInstance<HeaderRow>().first { it.group.key == "erairaws" }
        assertTrue(header.hidden)
        // Phone too: every group has a header, even one of a single release
        val phone = groupRows(groups, hidden, GroupingUi(showHidden = true), isTv = false)
        assertEquals(groups.size, phone.count { it is HeaderRow })
        // Hidden again while its chip is picked: the filter lets it go (else nothing would show)
        val picked = selectChip(GroupingUi(showHidden = true), "erairaws", multi = true)
        val again = toggleShowHidden(picked, hidden)
        assertEquals(emptySet<String>(), again.filter)
        assertEquals(groups.size - 1, visibleGroups(groups, hidden, again).size)
        // A new search: hidden groups closed, the top groups open up to the card budget
        assertEquals(setOf("erairaws"), initialGroupingUi(groups, hidden, openCards = 2).collapsed)
        assertEquals(setOf(UNKNOWN_GROUP_KEY), initialGroupingUi(groups, emptySet(), openCards = 2).collapsed)
    }

    @Test
    fun tvListsAFewCardsPerGroupThenShowMore() {
        val episodes = (1..5).map { r("[SubsPlease] Show - %02d (1080p).mkv".format(it), seeders = 100 - it, hash = 20 + it) }
        val five = groupResults(episodes)
        val capped = groupRows(five, emptySet(), GroupingUi(), isTv = true)
        assertEquals(1 + TV_CARDS_PER_GROUP + 1, capped.size)
        assertEquals(2, (capped.last() as MoreRow).more)
        val all = groupRows(five, emptySet(), GroupingUi(showAll = setOf("subsplease")), isTv = true)
        assertEquals(6, all.size)
        assertEquals(1, groupRows(five, emptySet(), GroupingUi(collapsed = setOf("subsplease")), isTv = true).size)

        // Back from the player on the last card: filter cleared, group opened past the cap, variant picked
        val target = episodes.last()
        val revealed = revealResult(
            five, emptySet(), GroupingUi(filter = setOf("other"), collapsed = setOf("subsplease")), target.key,
        )!!
        assertTrue(revealed.filter.isEmpty())
        assertTrue("subsplease" !in revealed.collapsed)
        assertTrue("subsplease" in revealed.showAll)
        assertEquals(target.key, revealed.variants.values.single())
        assertNull(revealResult(five, emptySet(), GroupingUi(), erai.key))
    }

    /** The rows' keys are the LazyColumn's: two equal ones crash the Search page. */
    @Test
    fun everyRowOfTheListHasItsOwnKey() {
        val listed = results +
            (1..5).map { r("[SubsPlease] Show - %02d (1080p).mkv".format(it), seeders = 50, hash = 30 + it) } +
            // No group, the same name twice (two uploads), and a name that is a group's key
            r("Frieren episode 28 upload", seeders = 5, hash = 40) +
            r("subsplease", seeders = 4, hash = 41) +
            r("[Unknown] Frieren - 28 (1080p).mkv", seeders = 3, hash = 42)
        val all = groupResults(listed)
        assertEquals(listed.map { it.key }.toSet().size, all.sumOf { it.size }) // nothing dropped
        val hidden = setOf("erairaws")
        for (isTv in listOf(true, false)) {
            for (ui in listOf(GroupingUi(), GroupingUi(showHidden = true, showAll = setOf("subsplease")))) {
                val keys = groupRows(all, hidden, ui, isTv).map { it.key }
                assertEquals("isTv=$isTv $ui", keys.size, keys.toSet().size)
            }
        }
        assertTrue(groupRows(all, hidden, GroupingUi(), isTv = true).any { it is MoreRow })
    }

    @Test
    fun theCardShowsThePickedThenWatchedThenFavoriteVariant() {
        val card = groups.first { it.key == "subsplease" }.cards[0]
        val none = emptySet<String>()
        assertEquals(sp1080, selectedVariant(card, GroupingUi(), none, none))
        assertEquals(sp720, selectedVariant(card, GroupingUi(), none, setOf(sp720.key)))
        assertEquals(sp720, selectedVariant(card, GroupingUi(), setOf(sp720.key), setOf(sp1080.key)))
        val picked = GroupingUi(variants = mapOf(card.id to sp1080.key))
        assertEquals(sp1080, selectedVariant(card, picked, setOf(sp720.key), none))
        // Equal labels get the size; an empty one is the size
        assertEquals(
            listOf("1080p · 1.4 GiB", "1080p · 700 MiB", "350 MiB"),
            distinctLabels(listOf(sp1080, sp720, sp720.copy(size = "350 MiB")), listOf("1080p", "1080p", "")),
        )
    }
}
