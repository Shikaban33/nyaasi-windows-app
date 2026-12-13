package com.nyaatorrent.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.CardActions
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.PageTitle

@Composable
fun FavoritesScreen(vm: AppViewModel, actions: CardActions) {
    val favorites by vm.favorites.collectAsStateWithLifecycle()
    vm.history.collectAsStateWithLifecycle() // refresh "last watched" lines
    var expanded by rememberSaveable { mutableStateOf<String?>(null) }
    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            PageTitle(
                "Favorites",
                if (favorites.isEmpty()) null else "${favorites.size} saved",
            )
        }
        if (favorites.isEmpty()) {
            item { Hint("Tap the heart on a search result to keep it here.") }
        }
        items(favorites, key = { it.key }) { result ->
            ResultCard(
                result = result,
                vm = vm,
                actions = actions,
                favorite = true,
                expanded = expanded == result.key,
                onToggleExpanded = { expanded = if (expanded == result.key) null else result.key },
                info = vm.watchInfo(result.key),
            )
        }
    }
}
