package com.nyaatorrent.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import coil3.compose.AsyncImage
import com.nyaatorrent.data.AniList
import com.nyaatorrent.data.HomeEntry
import com.nyaatorrent.data.formatWait
import com.nyaatorrent.data.searchTerm
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.HomeState
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.MoonMark
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.SectionTitle
import com.nyaatorrent.ui.components.focusRing
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette
import java.time.LocalDate
import java.time.LocalTime

private val PosterShape = RoundedCornerShape(14.dp)

@Composable
fun HomeScreen(vm: AppViewModel, showBrand: Boolean, onMoonTap: () -> Unit) {
    val p = LocalPalette.current
    val state by vm.home.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { vm.loadHome() }
    val (season, year) = AniList.seasonOf(LocalDate.now())
    val greeting = when (LocalTime.now().hour) {
        in 5..11 -> "Good morning"
        in 12..17 -> "Good afternoon"
        in 18..22 -> "Good evening"
        else -> "Good night"
    }

    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(top = 18.dp, bottom = 24.dp),
    ) {
        item {
            // One root per lazy item (several roots would overlap)
            Row(Modifier.padding(start = 18.dp, end = 18.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(greeting, style = MaterialTheme.typography.displaySmall, color = p.text)
                    Hint("What's airing in ${AniList.pretty(season)} $year. ${if (LocalIsTv.current) "Select" else "Tap"} a show to search for it.")
                }
                if (showBrand) MoonMark(30.dp, Modifier.clickable(onClick = onMoonTap))
            }
        }
        when (val s = state) {
            HomeState.Loading -> item {
                Box(Modifier.fillMaxWidth().height(260.dp), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = p.primary)
                }
            }
            is HomeState.Failed -> item {
                Column(Modifier.padding(18.dp)) {
                    Hint(s.message, color = p.error)
                    Spacer(Modifier.height(10.dp))
                    PillButton("Try again", { vm.loadHome(force = true) }, kind = ButtonKind.PRIMARY)
                }
            }
            is HomeState.Loaded -> items(s.sections, key = { it.heading }) { section ->
                Column {
                    SectionTitle(section.heading, Modifier.padding(start = 18.dp, top = 10.dp))
                    PosterRow(section.entries) { vm.searchFor(searchTerm(it.title)) }
                }
            }
        }
    }
}

@Composable
private fun PosterRow(entries: List<HomeEntry>, onClick: (HomeEntry) -> Unit) {
    val isTv = LocalIsTv.current
    val width = if (isTv) 150.dp else 118.dp
    LazyRow(
        contentPadding = PaddingValues(horizontal = 18.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        items(entries, key = { it.title }) { entry ->
            Poster(entry, width) { onClick(entry) }
        }
    }
}

@Composable
private fun Poster(entry: HomeEntry, width: androidx.compose.ui.unit.Dp, onClick: () -> Unit) {
    val p = LocalPalette.current
    Column(Modifier.width(width).padding(vertical = 6.dp)) {
        AsyncImage(
            model = entry.coverUrl,
            contentDescription = entry.title,
            contentScale = ContentScale.Crop,
            modifier = Modifier
                .focusRing(PosterShape, grow = 1.06f)
                .clip(PosterShape)
                .background(p.glassStrong)
                .clickable(onClick = onClick)
                .size(width, width * 1.41f),
        )
        Spacer(Modifier.height(6.dp))
        Text(
            entry.title, color = p.text, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            maxLines = 2, overflow = TextOverflow.Ellipsis, lineHeight = 16.sp,
        )
        val caption = listOfNotNull(
            when {
                entry.nextEpisode != null && entry.nextEpisodeIn != null ->
                    "Ep ${entry.nextEpisode} in ${formatWait(entry.nextEpisodeIn).substringBefore(' ')}"
                entry.format.isNotEmpty() -> entry.format
                else -> null
            },
            entry.score?.let { "$it%" },
        ).joinToString(" · ")
        if (caption.isNotEmpty()) Text(caption, color = p.muted, fontSize = 11.sp, maxLines = 1)
    }
}
