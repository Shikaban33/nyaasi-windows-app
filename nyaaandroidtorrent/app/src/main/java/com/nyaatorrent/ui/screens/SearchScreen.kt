package com.nyaatorrent.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.data.Categories
import com.nyaatorrent.data.SearchFilter
import com.nyaatorrent.data.SortOption
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.CardActions
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.components.KeyboardOnSelect
import com.nyaatorrent.ui.components.OptionPicker
import com.nyaatorrent.ui.components.PageTitle
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.SectionTitle
import com.nyaatorrent.ui.theme.LocalPalette

/** List items above the first result: title, search box, filters, "Search results". */
private const val RESULTS_START = 4

@Composable
fun SearchScreen(vm: AppViewModel, actions: CardActions) {
    val p = LocalPalette.current
    val state by vm.search.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val favorites by vm.favorites.collectAsStateWithLifecycle()
    // One lookup per card instead of a scan of the favorites
    val favoriteKeys = remember(favorites) { favorites.mapTo(HashSet()) { it.key } }
    vm.history.collectAsStateWithLifecycle() // refresh "last watched" lines
    var expanded by rememberSaveable { mutableStateOf<String?>(null) }
    val focus = LocalFocusManager.current
    // TV: put the remote on the first result when new results arrive (picking a
    // show on Home, a search, a new sort), instead of back at the sidebar
    val isTv = LocalIsTv.current
    // Back from the player: return to the Watch button that was pressed
    val firstResult = remember { FocusRequester() }
    val returnWatch = remember { FocusRequester() }
    val listState = rememberLazyListState()
    val returnIndex = remember(state.results) {
        state.results.indexOfFirst { it.key + it.name == vm.lastWatchedResult }
    }
    LaunchedEffect(state.results, state.loading) {
        if (isTv && !state.loading && state.results.isNotEmpty()) {
            if (returnIndex >= 0) listState.scrollToItem(RESULTS_START + returnIndex)
            withFrameNanos { } // let the list lay out the card
            runCatching { if (returnIndex >= 0) returnWatch.requestFocus() else firstResult.requestFocus() }
        }
    }
    val submit = {
        focus.clearFocus()
        expanded = null
        vm.search()
    }

    LazyColumn(
        Modifier.fillMaxSize(),
        state = listState,
        contentPadding = PaddingValues(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item { PageTitle("Search") }
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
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
        }
        item {
            FlowRow(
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
                OptionPicker("Sort by", settings.sort, SortOption.entries, { s ->
                    vm.updateSettings { it.copy(sort = s) }
                    if (state.searched) vm.search()
                }, pickerWidth, display = { it.label })
            }
        }
        if (state.loading) item { LinearProgressIndicator(Modifier.fillMaxWidth(), color = p.primary) }
        if (state.error.isNotEmpty()) item { Hint(state.error, color = p.error) }
        if (state.searched && !state.loading && state.error.isEmpty()) {
            item {
                SectionTitle(
                    "Search results",
                    trailing = if (state.results.isEmpty()) "nothing found" else "${state.results.size} results",
                )
            }
        }
        if (state.query.isBlank() && !state.loading && settings.searchHistory.isNotEmpty()) {
            item { SectionTitle("Recent searches") }
            item {
                FlowRow(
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
            }
        }
        if (!state.searched && !state.loading) {
            item {
                Box(Modifier.padding(top = 30.dp)) {
                    Hint("Type a show's name, or pick one on the Home page.")
                }
            }
        }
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
        item { Spacer(Modifier.height(12.dp)) }
    }
}
