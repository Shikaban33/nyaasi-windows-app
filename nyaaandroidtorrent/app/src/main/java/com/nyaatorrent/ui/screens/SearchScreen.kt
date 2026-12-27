package com.nyaatorrent.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.MoreHoriz
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.focusRestorer
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.data.Categories
import com.nyaatorrent.data.SearchFilter
import com.nyaatorrent.data.SortOption
import com.nyaatorrent.torrent.CHIPS_SHOWN
import com.nyaatorrent.torrent.CardRow
import com.nyaatorrent.torrent.GroupingUi
import com.nyaatorrent.torrent.HeaderRow
import com.nyaatorrent.torrent.HiddenRow
import com.nyaatorrent.torrent.MoreRow
import com.nyaatorrent.torrent.ResultGroup
import com.nyaatorrent.torrent.TV_CARDS_PER_GROUP
import com.nyaatorrent.torrent.chipGroups
import com.nyaatorrent.torrent.groupRows
import com.nyaatorrent.torrent.selectedVariant
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.CardActions
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.KeyboardOnSelect
import com.nyaatorrent.ui.components.OptionPicker
import com.nyaatorrent.ui.components.PageTitle
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.PillShape
import com.nyaatorrent.ui.components.SectionTitle
import com.nyaatorrent.ui.components.focusRing
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull

// The list's items above the results, by key: the return-to-Watch scroll counts them
// from this same list instead of a fixed offset.
private const val HEAD_TITLE = "head:title"
private const val HEAD_SEARCH = "head:search"
private const val HEAD_PICKERS = "head:pickers"
private const val HEAD_LOADING = "head:loading"
private const val HEAD_ERROR = "head:error"
private const val HEAD_RESULTS = "head:results"
private const val HEAD_CHIPS = "head:chips"
private const val HEAD_RECENT_TITLE = "head:recent-title"
private const val HEAD_RECENT = "head:recent"
private const val HEAD_HINT = "head:hint"

/** The "Hidden groups: hide again" footer pressed (no group key looks like it: keys are letters and digits). */
private const val HIDE_AGAIN = "hide-again"

/** How long the return to the watched card waits for its group to open. */
private const val REVEAL_TIMEOUT_MS = 1_000L

private val GroupHeaderShape = RoundedCornerShape(12.dp)

@Composable
fun SearchScreen(vm: AppViewModel, actions: CardActions) {
    val p = LocalPalette.current
    val state by vm.search.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val favorites by vm.favorites.collectAsStateWithLifecycle()
    // One lookup per card instead of a scan of the favorites
    val favoriteKeys = remember(favorites) { favorites.mapTo(HashSet()) { it.key } }
    // Refreshes "last watched" lines; a merged card opens at the quality you watched
    val history by vm.history.collectAsStateWithLifecycle()
    val grouping by vm.grouping.collectAsStateWithLifecycle()
    var expanded by rememberSaveable { mutableStateOf<String?>(null) }
    val focus = LocalFocusManager.current
    // TV: put the remote on the first result when new results arrive (picking a
    // show on Home, a search, a new sort), instead of back at the sidebar
    val isTv = LocalIsTv.current
    // Back from the player: return to the Watch button that was pressed
    val firstResult = remember { FocusRequester() }
    val returnWatch = remember { FocusRequester() }
    val listState = rememberLazyListState()
    val grouped = settings.groupResults
    val hidden = remember(settings.hiddenGroups) { settings.hiddenGroups.keys.toSet() }
    val rows = remember(state.groups, hidden, grouping, isTv) { groupRows(state.groups, hidden, grouping, isTv) }
    val firstCardKey = rows.firstOrNull { it is CardRow }?.key

    val showResultsTitle = state.searched && !state.loading && state.error.isEmpty()
    val head = buildList {
        add(HEAD_TITLE)
        add(HEAD_SEARCH)
        add(HEAD_PICKERS)
        if (state.loading) add(HEAD_LOADING)
        if (state.error.isNotEmpty()) add(HEAD_ERROR)
        if (showResultsTitle) add(HEAD_RESULTS)
        if (showResultsTitle && grouped && state.groups.isNotEmpty()) add(HEAD_CHIPS)
        if (state.query.isBlank() && !state.loading && settings.searchHistory.isNotEmpty()) {
            add(HEAD_RECENT_TITLE)
            add(HEAD_RECENT)
        }
        if (!state.searched && !state.loading) add(HEAD_HINT)
    }

    val returnIndex = remember(state.results) {
        state.results.indexOfFirst { it.key + it.name == vm.lastWatchedResult }
    }
    val latestRows by rememberUpdatedState(rows)
    val headSize by rememberUpdatedState(head.size)
    LaunchedEffect(state.results, state.loading) {
        if (state.loading || state.results.isEmpty()) return@LaunchedEffect
        if (grouped) {
            // Back from the player: the VM opens the watched card's group and picks its variant
            val target = vm.takeGroupedReturn()
            if (!isTv) return@LaunchedEffect
            if (target != null) {
                val index = withTimeoutOrNull(REVEAL_TIMEOUT_MS) {
                    snapshotFlow { latestRows.indexOfFirst { it is CardRow && target in it.card } }.first { it >= 0 }
                }
                if (index != null) listState.scrollToItem(headSize + index)
            }
            withFrameNanos { } // let the list lay out the card
            runCatching { if (target != null) returnWatch.requestFocus() else firstResult.requestFocus() }
                .onFailure { } // nothing to focus: the remote stays where it is
        } else if (isTv) {
            if (returnIndex >= 0) listState.scrollToItem(headSize + returnIndex)
            withFrameNanos { } // let the list lay out the card
            runCatching { if (returnIndex >= 0) returnWatch.requestFocus() else firstResult.requestFocus() }
                .onFailure { } // nothing to focus: the remote stays where it is
        }
    }
    // TV: "Show N more" goes away when pressed; the remote lands on the first card it revealed
    var focusCard by remember { mutableStateOf<String?>(null) }
    val focusCardRequester = remember { FocusRequester() }
    LaunchedEffect(focusCard) {
        if (focusCard != null) {
            withFrameNanos { }
            withFrameNanos { }
            runCatching { focusCardRequester.requestFocus() }.onFailure { } // the card isn't there
            focusCard = null
        }
    }
    // TV: hiding a group takes its header (or chip) away from under the remote; it moves to the
    // next group's header, else the one before, else the "Hidden groups" row
    var focusAfterHide by remember { mutableStateOf<String?>(null) } // the group hidden, or HIDE_AGAIN
    var focusHeader by remember { mutableStateOf<String?>(null) }
    val focusHeaderRequester = remember { FocusRequester() }
    val hiddenRowRequester = remember { FocusRequester() }
    val latestGroups by rememberUpdatedState(state.groups)
    LaunchedEffect(focusAfterHide) {
        val gone = focusAfterHide ?: return@LaunchedEffect
        // The list without the group(s) (the setting that hides one may take a moment)
        val left = withTimeoutOrNull(REVEAL_TIMEOUT_MS) {
            snapshotFlow {
                if (gone == HIDE_AGAIN) {
                    latestRows.any { it is HiddenRow && !it.showing }
                } else {
                    latestRows.none { it is HeaderRow && it.group.key == gone }
                }
            }.first { it }
        }
        if (left != null) {
            val headers = latestRows.filterIsInstance<HeaderRow>()
            val place = { key: String -> latestGroups.indexOfFirst { it.key == key } }
            val at = place(gone)
            val target = if (gone == HIDE_AGAIN) {
                null
            } else {
                headers.firstOrNull { place(it.group.key) > at } ?: headers.lastOrNull { place(it.group.key) < at }
            }
            val index = latestRows.indexOfFirst { if (target != null) it === target else it is HiddenRow }
            if (index >= 0) {
                val key = latestRows[index].key
                if (listState.layoutInfo.visibleItemsInfo.none { it.key == key }) {
                    listState.scrollToItem(headSize + index)
                }
                focusHeader = target?.group?.key
                withFrameNanos { }
                withFrameNanos { }
                runCatching { (if (target != null) focusHeaderRequester else hiddenRowRequester).requestFocus() }
                    .onFailure { } // the row isn't there
                focusHeader = null
            }
        }
        focusAfterHide = null
    }
    val submit = {
        focus.clearFocus()
        expanded = null
        vm.search()
    }
    val hideGroup = { g: ResultGroup ->
        vm.hideGroup(g.key, if (g.isUnknown) "${g.name} (no group)" else g.name)
        // Hidden groups shown for this search: its header stays, and the focus with it
        if (isTv && !grouping.showHidden) focusAfterHide = g.key
    }

    LazyColumn(
        Modifier.fillMaxSize(),
        state = listState,
        contentPadding = PaddingValues(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        for (id in head) {
            item(key = id) {
                when (id) {
                    HEAD_TITLE -> PageTitle("Search")
                    HEAD_SEARCH -> Row(verticalAlignment = Alignment.CenterVertically) {
                        KeyboardOnSelect(Modifier.weight(1f)) { fieldModifier ->
                            OutlinedTextField(
                                value = state.query,
                                onValueChange = vm::setQuery,
                                placeholder = { Text("Search Nyaa…", color = p.faint) },
                                leadingIcon = { Icon(Icons.Filled.Search, null, tint = p.muted) },
                                singleLine = true,
                                shape = RoundedCornerShape(50),
                                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                                keyboardActions = KeyboardActions(onSearch = { submit() }),
                                colors = OutlinedTextFieldDefaults.colors(
                                    focusedBorderColor = p.primary, unfocusedBorderColor = p.edgeStrong,
                                    focusedContainerColor = p.field, unfocusedContainerColor = p.field,
                                    focusedTextColor = p.text, unfocusedTextColor = p.text, cursorColor = p.primary,
                                ),
                                // Back on the page: a tap into the box starts a new search
                                modifier = fieldModifier.onFocusChanged { if (it.isFocused) vm.startEditingQuery() },
                            )
                        }
                        Spacer(Modifier.width(10.dp))
                        PillButton("Search", { submit() }, kind = ButtonKind.PRIMARY)
                    }
                    HEAD_PICKERS -> FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        val pickerWidth = Modifier.width(172.dp)
                        OptionPicker("Category", settings.category, Categories.all.keys.toList(), { c ->
                            vm.updateSettings { it.copy(category = c, subcategory = Categories.ALL_SUBCATEGORIES) }
                        }, pickerWidth)
                        OptionPicker("Subcategory", settings.subcategory, Categories.subcategoryNames(settings.category), { s ->
                            vm.updateSettings { it.copy(subcategory = s) }
                        }, pickerWidth)
                        OptionPicker("Filter", settings.filter, SearchFilter.entries, { f ->
                            vm.updateSettings { it.copy(filter = f) }
                        }, pickerWidth, display = { it.label })
                        // Grouped: orders the cards inside each group (groups keep their own order)
                        OptionPicker("Sort by", settings.sort, SortOption.entries, { s ->
                            vm.updateSettings { it.copy(sort = s) }
                            if (state.searched) vm.search()
                        }, pickerWidth, display = { it.label })
                        OptionPicker("View", settings.groupResults, listOf(true, false), vm::setGroupedResults,
                            pickerWidth, display = { if (it) "Grouped" else "Flat" })
                    }
                    HEAD_LOADING -> LinearProgressIndicator(Modifier.fillMaxWidth(), color = p.primary)
                    HEAD_ERROR -> Hint(state.error, color = p.error)
                    HEAD_RESULTS -> {
                        val trailing = when {
                            state.results.isEmpty() -> "nothing found"
                            grouped -> "${state.results.size} results · ${state.groups.size} groups"
                            else -> "${state.results.size} results"
                        }
                        SectionTitle("Search results", trailing = trailing)
                    }
                    HEAD_CHIPS -> GroupChipRow(
                        groups = chipGroups(state.groups, hidden, grouping),
                        ui = grouping,
                        multi = !isTv,
                        onSelect = { key -> vm.selectGroupChip(key, multi = !isTv) },
                        onMore = vm::toggleAllGroupChips,
                        onHide = hideGroup,
                    )
                    HEAD_RECENT_TITLE -> SectionTitle("Recent searches")
                    HEAD_RECENT -> FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        settings.searchHistory.forEach { term ->
                            PillButton(term, {
                                focus.clearFocus()
                                expanded = null
                                vm.search(term)
                            }, compact = true)
                        }
                        PillButton("Clear", vm::clearSearchHistory, kind = ButtonKind.DANGER, compact = true)
                    }
                    HEAD_HINT -> Box(Modifier.padding(top = 30.dp)) {
                        Hint("Type a show's name, or pick one on the Home page.")
                    }
                }
            }
        }
        if (!grouped) {
            itemsIndexed(state.results, key = { _, it -> it.key + it.name }) { index, result ->
                ResultCard(
                    headerFocus = if (index == 0) firstResult else null,
                    watchFocus = if (index == returnIndex) returnWatch else null,
                    result = result,
                    vm = vm,
                    actions = actions,
                    favorite = result.key in favoriteKeys,
                    expanded = expanded == result.key + result.name,
                    onToggleExpanded = {
                        val id = result.key + result.name
                        expanded = if (expanded == id) null else id
                    },
                    info = vm.watchInfo(result.key),
                )
            }
        } else {
            for (row in rows) {
                when (row) {
                    // Phone: the header stays pinned while its cards scroll (and collapses them).
                    // TV: a plain item; a pinned one would cover the focused card under it
                    is HeaderRow -> if (isTv) {
                        item(key = row.key, contentType = "header") {
                            GroupHeader(
                                row, { vm.toggleGroupCollapsed(row.group.key) }, { hideGroup(row.group) },
                                { vm.unhideGroup(row.group.key) },
                                focus = if (row.group.key == focusHeader) focusHeaderRequester else null,
                            )
                        }
                    } else {
                        stickyHeader(key = row.key, contentType = "header") { _ ->
                            GroupHeader(
                                row, { vm.toggleGroupCollapsed(row.group.key) }, { hideGroup(row.group) },
                                { vm.unhideGroup(row.group.key) },
                            )
                        }
                    }
                    is CardRow -> item(key = row.key, contentType = "card") {
                        val card = row.card
                        val selected = selectedVariant(card, grouping, history.keys, favoriteKeys)
                        val watched = vm.lastWatchedKey
                        ResultCard(
                            headerFocus = when (card.id) {
                                focusCard -> focusCardRequester
                                else -> if (row.key == firstCardKey) firstResult else null
                            },
                            watchFocus = if (watched != null && watched in card) returnWatch else null,
                            result = selected,
                            vm = vm,
                            actions = actions,
                            favorite = selected.key in favoriteKeys,
                            expanded = expanded == card.id,
                            onToggleExpanded = { expanded = if (expanded == card.id) null else card.id },
                            info = vm.watchInfo(selected.key),
                            variants = card.variants,
                            labels = card.labels,
                            onSelectVariant = { vm.selectVariant(card.id, it.key) },
                            coverName = card.coverName,
                            cardId = card.id,
                        )
                    }
                    is MoreRow -> item(key = row.key, contentType = "more") {
                        Box {
                            PillButton("Show ${row.more} more from ${row.group.name}", {
                                focusCard = row.group.cards.getOrNull(TV_CARDS_PER_GROUP)?.id
                                vm.showAllOfGroup(row.group.key)
                            }, compact = true)
                        }
                    }
                    is HiddenRow -> item(key = row.key, contentType = "hidden") {
                        Box {
                            PillButton(
                                if (row.showing) "Hidden groups (${row.count}): hide again" else "Hidden groups (${row.count}): show",
                                {
                                    vm.toggleShowHiddenGroups()
                                    if (isTv && row.showing) focusAfterHide = HIDE_AGAIN
                                },
                                Modifier.focusRequester(hiddenRowRequester),
                                compact = true,
                            )
                        }
                    }
                }
            }
        }
        item { Spacer(Modifier.height(12.dp)) }
    }
}

/** The menu key on a TV remote opens a group's options (as a long press of OK does). */
private fun menuKey(event: KeyEvent, open: () -> Unit): Boolean {
    if (event.key != Key.Menu) return false
    if (event.type == KeyEventType.KeyUp) open()
    return true
}

/**
 * A release group's header: OK / a tap opens or collapses it (focus stays on it), a long
 * press, the menu key or its "⋯" button offers to hide the group (or show a hidden one again).
 */
@Composable
private fun GroupHeader(
    row: HeaderRow,
    onToggle: () -> Unit,
    onHide: () -> Unit,
    onUnhide: () -> Unit,
    focus: FocusRequester? = null,
) {
    val p = LocalPalette.current
    val group = row.group
    var menu by remember { mutableStateOf(false) }
    Row(
        Modifier
            .fillMaxWidth()
            .clip(GroupHeaderShape)
            .background(p.popup) // opaque: the cards scroll under a pinned header
            .border(1.dp, p.edge, GroupHeaderShape)
            .padding(4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier
                .weight(1f)
                .then(if (focus != null) Modifier.focusRequester(focus) else Modifier)
                .focusRing(GroupHeaderShape, grow = 1.01f)
                .onKeyEvent { menuKey(it) { menu = true } }
                .clip(GroupHeaderShape)
                .combinedClickable(
                    onClickLabel = if (row.collapsed) "Expand group" else "Collapse group",
                    onLongClickLabel = "Group options",
                    onLongClick = { menu = true },
                    onClick = onToggle,
                )
                .semantics {
                    heading()
                    stateDescription = if (row.collapsed) "Collapsed" else "Expanded"
                }
                .heightIn(min = 40.dp)
                .padding(horizontal = 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                group.name, color = if (row.hidden) p.muted else p.text, fontWeight = FontWeight.SemiBold,
                fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f, fill = false),
            )
            Spacer(Modifier.width(10.dp))
            Text(
                "${group.size} · ${group.seeders} seeders" + if (row.hidden) " · hidden" else "",
                color = p.muted, fontSize = 12.sp, maxLines = 1,
                modifier = Modifier.weight(1f),
            )
            Icon(
                if (row.collapsed) Icons.Filled.ExpandMore else Icons.Filled.ExpandLess,
                contentDescription = null, tint = p.muted, modifier = Modifier.size(20.dp),
            )
        }
        Spacer(Modifier.width(4.dp))
        Box {
            Box(
                Modifier
                    .focusRing(GroupHeaderShape)
                    .clip(GroupHeaderShape)
                    .clickable(onClickLabel = "Group options") { menu = true }
                    .size(40.dp),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Filled.MoreHoriz, contentDescription = "Options for ${group.name}", tint = p.muted)
            }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(
                    text = { Text(if (row.hidden) "Show ${group.name} again" else "Hide ${group.name}") },
                    onClick = {
                        menu = false
                        if (row.hidden) onUnhide() else onHide()
                    },
                )
            }
        }
    }
}

/**
 * "All N" and a chip per group, in the headers' order: the first [CHIPS_SHOWN] then "More…"
 * (picked groups always show). Entering the row with the remote lands on the picked chip.
 */
@Composable
private fun GroupChipRow(
    groups: List<ResultGroup>,
    ui: GroupingUi,
    multi: Boolean,
    onSelect: (String?) -> Unit,
    onMore: () -> Unit,
    onHide: (ResultGroup) -> Unit,
) {
    val picked = remember { FocusRequester() }
    val shown = if (ui.allChips || groups.size <= CHIPS_SHOWN + 1) {
        groups
    } else {
        groups.filterIndexed { i, g -> i < CHIPS_SHOWN || g.key in ui.filter }
    }
    val firstPicked = groups.firstOrNull { it.key in ui.filter }?.key
    FlowRow(
        Modifier.focusRestorer(picked).focusGroup(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        GroupChip(
            "All ${groups.sumOf { it.size }}", ui.filter.isEmpty(), multi, { onSelect(null) },
            if (firstPicked == null) Modifier.focusRequester(picked) else Modifier,
        )
        for (g in shown) {
            GroupChip(
                "${g.name} ${g.size}", g.key in ui.filter, multi, { onSelect(g.key) },
                if (g.key == firstPicked) Modifier.focusRequester(picked) else Modifier,
                hideLabel = "Hide ${g.name}",
                onHide = { onHide(g) },
            )
        }
        if (ui.allChips || shown.size < groups.size) {
            GroupChip(if (ui.allChips) "Fewer" else "More…", selected = false, multi = false, onClick = onMore)
        }
    }
}

/** A filter chip (focus ring, long press / menu key for [hideLabel]'s menu when given). */
@Composable
private fun GroupChip(
    label: String,
    selected: Boolean,
    multi: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    hideLabel: String? = null,
    onHide: () -> Unit = {},
) {
    val p = LocalPalette.current
    var menu by remember { mutableStateOf(false) }
    Box(modifier) {
        Row(
            Modifier
                .focusRing()
                .onKeyEvent { hideLabel != null && menuKey(it) { menu = true } }
                .clip(PillShape)
                .background(if (selected) p.primary.copy(alpha = 0.22f) else p.glassStrong)
                .border(1.dp, if (selected) p.primary else p.edgeStrong, PillShape)
                .combinedClickable(
                    role = if (multi) Role.Checkbox else Role.RadioButton,
                    onLongClickLabel = hideLabel,
                    onLongClick = if (hideLabel != null) ({ menu = true }) else null,
                    onClick = onClick,
                )
                .semantics { this.selected = selected }
                .heightIn(min = 34.dp)
                .padding(horizontal = 14.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (selected) {
                Icon(Icons.Filled.Check, contentDescription = null, tint = p.primary, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
            }
            Text(
                label, color = if (selected) p.primary else p.text,
                style = MaterialTheme.typography.labelLarge, maxLines = 1,
            )
        }
        if (hideLabel != null) {
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text(hideLabel) }, onClick = {
                    menu = false
                    onHide()
                })
            }
        }
    }
}
