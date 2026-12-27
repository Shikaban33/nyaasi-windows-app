package com.nyaatorrent.ui.screens

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import coil3.compose.AsyncImage
import com.nyaatorrent.data.AnimeInfo
import com.nyaatorrent.data.SearchResult
import com.nyaatorrent.data.episodeLabel
import com.nyaatorrent.data.formatBytes
import com.nyaatorrent.data.formatTime
import com.nyaatorrent.data.formatWait
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.CardActions
import com.nyaatorrent.ui.DetailsState
import com.nyaatorrent.ui.EpisodesState
import com.nyaatorrent.torrent.ReleaseWarnings
import com.nyaatorrent.torrent.VideoFile
import com.nyaatorrent.ui.components.Badge
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.Chip
import com.nyaatorrent.ui.components.GlassCard
import com.nyaatorrent.ui.components.HeartButton
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.KeyboardOnSelect
import com.nyaatorrent.ui.components.PillShape
import com.nyaatorrent.ui.components.focusRing
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette
import kotlinx.coroutines.delay

private const val EXPAND_MS = 380
private val HeaderShape = RoundedCornerShape(12.dp)
private val EpisodeListMaxHeight = 420.dp // about 10 rows; longer lists scroll
private const val EPISODE_CONTEXT_ROWS = 2 // episodes shown above the current one
/** Switching variants waits this long before warming the new one: quick hops don't warm each. */
private const val VARIANT_PREWARM_DELAY_MS = 400L

/**
 * One torrent on a glass card. Tapping the card (or OK on its title with a TV
 * remote) opens the show's details in place. The title and the buttons are
 * separate focus stops, so the D-pad can reach Watch, Download and the heart.
 *
 * A merged release (grouped search results) passes its [variants] (the same release in other
 * qualities) with their pill [labels]: [result] is the chosen one, and drives everything on the
 * card but the cover and the AniList details, which follow [coverName] (one name per release).
 * [cardId] keys the card's own state (episode list open) across variant switches. [groupTag]:
 * the release group's name, on a card shown without its group's header.
 */
@Composable
fun ResultCard(
    result: SearchResult,
    vm: AppViewModel,
    actions: CardActions,
    favorite: Boolean,
    expanded: Boolean,
    onToggleExpanded: () -> Unit,
    info: String = "",
    headerFocus: FocusRequester? = null,
    watchFocus: FocusRequester? = null,
    variants: List<SearchResult> = listOf(result),
    labels: List<String> = emptyList(),
    onSelectVariant: (SearchResult) -> Unit = {},
    coverName: String = result.name,
    cardId: String = result.key,
    groupTag: String? = null,
) {
    val p = LocalPalette.current
    val hasVariants = variants.size > 1 && labels.size == variants.size
    val pillFocus = remember { FocusRequester() }
    // Touch: a tap anywhere on the card that isn't a button (not focusable,
    // so the remote skips it and goes to the title and the buttons)
    val cardTap = Modifier.pointerInput(onToggleExpanded) { detectTapGestures { onToggleExpanded() } }
    val ownWatchFocus = remember { FocusRequester() }
    val watchButton = watchFocus ?: ownWatchFocus
    var episodesOpen by remember(cardId) { mutableStateOf(false) }
    val lite = vm.settings.collectAsStateWithLifecycle().value.liteMode
    // What the name says (release-picker, torrent/ReleaseChecks.kt): quality chips and safety
    // badges, parsed once per result (search results already off the main thread)
    val facts = remember(result.name, result.size) { vm.releaseFacts(result) }
    // Watch / Download on a flagged release (or one this device can't decode in hardware) ask first
    var confirm by remember(result.key) { mutableStateOf<PendingConfirm?>(null) }
    fun guarded(forWatch: Boolean, action: () -> Unit) {
        val warnings = vm.releaseWarnings(result, forWatch)
        if (warnings.isEmpty) {
            action()
        } else {
            confirm = PendingConfirm(forWatch, warnings, action)
        }
    }
    // Looking at it: get its torrent ready so Watch starts at once. Another variant picked:
    // wait a moment first, so hopping 1080p -> 720p -> 480p warms only where it stops
    val lastWarmed = remember(cardId) { mutableStateOf<String?>(null) }
    LaunchedEffect(result.key, expanded, episodesOpen) {
        if (expanded || episodesOpen) {
            val previous = lastWarmed.value
            if (previous != null && previous != result.key) delay(VARIANT_PREWARM_DELAY_MS)
            lastWarmed.value = result.key
            vm.prewarm(result)
        }
    }
    GlassCard(Modifier.fillMaxWidth().then(cardTap), highlighted = expanded) {
        Column(
            Modifier
                .then(if (headerFocus != null) Modifier.focusRequester(headerFocus) else Modifier)
                .focusProperties { down = if (hasVariants) pillFocus else watchButton } // remote: title -> quality / Watch
                .focusRing(HeaderShape, grow = 1.01f)
                .clip(HeaderShape)
                .clickable(onClickLabel = if (expanded) "Hide details" else "Show details", onClick = onToggleExpanded)
                .padding(4.dp),
        ) {
            Row {
                if (!lite) { // Lite mode: no AniList covers
                    CoverThumb(coverName, vm)
                    Spacer(Modifier.width(14.dp))
                }
                Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.Top) {
                        Text(
                            result.name, color = p.text, fontWeight = FontWeight.SemiBold, fontSize = 14.sp,
                            maxLines = if (expanded) 4 else 2, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        Icon(
                            if (expanded) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore,
                            contentDescription = null, tint = p.muted,
                            modifier = Modifier.padding(start = 6.dp).size(20.dp),
                        )
                    }
                    Spacer(Modifier.height(8.dp))
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        groupTag?.let { Badge(it, p.rose) }
                        for (badge in facts.badges) Badge(badge.text, if (badge.danger) p.error else p.warn)
                        Badge(result.size, p.primary)
                        Badge("${result.seeders} seeders", p.ok)
                        Badge("${result.leechers} leechers", p.warn)
                        if (result.trusted) Badge("Trusted", p.ok)
                        if (result.date.isNotEmpty()) Badge(result.date, p.muted)
                    }
                    if (facts.chips.isNotEmpty()) {
                        Spacer(Modifier.height(6.dp))
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            for (chip in facts.chips) Chip(chip)
                        }
                    }
                    if (info.isNotEmpty()) {
                        Spacer(Modifier.height(6.dp))
                        Text(info, color = p.primary, fontSize = 12.sp)
                    }
                }
            }
        }
        if (hasVariants) {
            Spacer(Modifier.height(10.dp))
            VariantPills(variants, labels, result.key, pillFocus, onSelectVariant)
        }
        Spacer(Modifier.height(10.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            // Wraps on narrow phones instead of squeezing the buttons
            FlowRow(
                Modifier.weight(1f),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PillButton(
                    "Watch", { guarded(forWatch = true) { actions.onWatch(result) } }, Modifier.focusRequester(watchButton),
                    kind = ButtonKind.PRIMARY, icon = Icons.Filled.PlayArrow, compact = true,
                )
                PillButton("Download", { guarded(forWatch = false) { actions.onDownload(result) } }, icon = Icons.Filled.Download, compact = true)
                PillButton(
                    "Episodes", { episodesOpen = !episodesOpen },
                    icon = Icons.Filled.VideoLibrary, compact = true,
                )
            }
            Spacer(Modifier.width(8.dp))
            HeartButton(favorite, {
                // Keep this variant picked: un-hearting the default one mustn't swap the card under you
                if (hasVariants) onSelectVariant(result)
                actions.onToggleFavorite(result)
            })
        }
        AnimatedVisibility(
            visible = episodesOpen,
            enter = expandVertically(tween(EXPAND_MS)) + fadeIn(tween(EXPAND_MS)),
            exit = shrinkVertically(tween(EXPAND_MS)) + fadeOut(tween(EXPAND_MS / 2)),
        ) {
            EpisodeList(result, vm) { episode -> guarded(forWatch = true) { vm.watchEpisode(result, episode) } }
        }
        AnimatedVisibility(
            visible = expanded && !lite, // Lite mode: no AniList details
            enter = expandVertically(tween(EXPAND_MS)) + fadeIn(tween(EXPAND_MS)),
            exit = shrinkVertically(tween(EXPAND_MS)) + fadeOut(tween(EXPAND_MS / 2)),
        ) {
            AnimeDetails(coverName, vm)
        }
    }
    confirm?.let { c ->
        ReleaseWarningDialog(
            c, result.name,
            onConfirm = {
                vm.acceptWarnings(result, c.warnings)
                confirm = null
                c.action()
            },
            onDismiss = { confirm = null },
        )
    }
}

/**
 * The release's qualities as pills (radio buttons): picking one switches the card to it.
 * Focus moving across them doesn't pick (no swapping facts or warming torrents on the way).
 */
@Composable
private fun VariantPills(
    variants: List<SearchResult>,
    labels: List<String>,
    selectedKey: String,
    selectedFocus: FocusRequester,
    onSelect: (SearchResult) -> Unit,
) {
    val p = LocalPalette.current
    val isTv = LocalIsTv.current
    FlowRow(
        Modifier.selectableGroup(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        variants.forEachIndexed { i, variant ->
            val selected = variant.key == selectedKey
            val label = labels[i]
            Box(
                Modifier
                    .then(if (selected) Modifier.focusRequester(selectedFocus) else Modifier)
                    .focusRing()
                    .clip(PillShape)
                    .background(if (selected) p.primary else p.glassStrong)
                    .border(1.dp, if (selected) p.primary else p.edgeStrong, PillShape)
                    .selectable(selected = selected, role = Role.RadioButton, onClick = { onSelect(variant) })
                    .semantics { contentDescription = "$label, ${variant.size}, ${variant.seeders} seeders" }
                    // Phones: a finger-sized target; TV: compact, the focus ring shows where you are
                    .heightIn(min = if (isTv) 32.dp else 40.dp)
                    .padding(horizontal = 12.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    label,
                    color = if (selected) p.onPrimary else p.text,
                    fontSize = 13.sp,
                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                    maxLines = 1,
                )
            }
        }
    }
}

/** Watch or Download waiting for the user's answer to [warnings]. */
private class PendingConfirm(val forWatch: Boolean, val warnings: ReleaseWarnings, val action: () -> Unit)

/** Why this release is flagged (or may not play well here), with "... anyway" and Cancel. */
@Composable
private fun ReleaseWarningDialog(c: PendingConfirm, name: String, onConfirm: () -> Unit, onDismiss: () -> Unit) {
    val p = LocalPalette.current
    val unsafe = c.warnings.safety.isNotEmpty()
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (unsafe) "This release looks suspicious" else "This device may struggle with this video") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(name, color = p.muted, fontSize = 13.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
                for (reason in c.warnings.safety) Text("• $reason")
                c.warnings.decode?.let { Text("• $it") }
            }
        },
        confirmButton = {
            TextButton(onConfirm) {
                Text(if (c.forWatch) "Watch anyway" else "Download anyway", color = if (unsafe) p.error else p.primary)
            }
        },
        dismissButton = { TextButton(onDismiss) { Text("Cancel") } },
        containerColor = p.popup,
    )
}

/** The torrent's video files; selecting one starts watching it ([onPlay]). */
@Composable
private fun EpisodeList(result: SearchResult, vm: AppViewModel, onPlay: (VideoFile) -> Unit) {
    val p = LocalPalette.current
    val state by remember(result.key) { vm.episodesFor(result) }.collectAsStateWithLifecycle()
    val history by vm.history.collectAsStateWithLifecycle()
    // Episode path -> its saved progress (most recent first in the history), for the rows below
    val progress = history[result.key].orEmpty()
    val progressByPath = remember(progress) { progress.reversed().associateBy { it.episodePath } }
    Column(Modifier.padding(top = 12.dp)) {
        HorizontalDivider(color = p.edge)
        Spacer(Modifier.height(10.dp))
        when (val s = state) {
            EpisodesState.Loading -> Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(18.dp), color = p.primary, strokeWidth = 2.dp)
                Spacer(Modifier.width(10.dp))
                Hint("Getting the episode list from Nyaa…")
            }
            is EpisodesState.Failed -> Column {
                Hint(s.message, color = p.error)
                Spacer(Modifier.height(8.dp))
                Box { PillButton("Try again", { vm.loadEpisodes(result) }, compact = true) }
            }
            is EpisodesState.Loaded -> when (s.episodes.size) {
                0 -> Hint("There are no video files in this torrent.")
                1 -> Hint("Just one video in this torrent: press Watch to play it.")
                else -> Column {
                    Hint("${s.episodes.size} episodes", Modifier.padding(bottom = 6.dp))
                    val last = progress.firstOrNull()?.episodePath
                    // A long batch (300+ episodes) scrolls inside the card, and opens at the
                    // current episode with a couple above it: watching episode 233 shouldn't
                    // mean scrolling down from episode 1. Reopening composes this again.
                    val listState = rememberLazyListState()
                    val currentIndex = remember(s.episodes, last) { s.episodes.indexOfFirst { it.path == last } }
                    LaunchedEffect(currentIndex) {
                        if (currentIndex >= 0) listState.scrollToItem((currentIndex - EPISODE_CONTEXT_ROWS).coerceAtLeast(0))
                    }
                    LazyColumn(
                        Modifier.fillMaxWidth().heightIn(max = EpisodeListMaxHeight),
                        state = listState,
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        items(s.episodes, key = { it.path }) { episode ->
                            val saved = progressByPath[episode.path]
                            val status = when {
                                saved == null -> ""
                                saved.isFinished -> "Watched"
                                else -> "at ${formatTime(saved.positionMs)}"
                            }
                            EpisodeRow(
                                episode, status, watched = saved?.isFinished == true, current = episode.path == last,
                            ) { onPlay(episode) }
                        }
                    }
                }
            }
        }
    }
}

private val ThumbShape = RoundedCornerShape(10.dp)

/** The show's cover from AniList (looked up from the release name), small. */
@Composable
private fun CoverThumb(releaseName: String, vm: AppViewModel) {
    val p = LocalPalette.current
    val state by remember(releaseName) { vm.detailsFor(releaseName) }.collectAsStateWithLifecycle()
    val info = (state as? DetailsState.Found)?.info
    Box(
        Modifier
            .size(width = 56.dp, height = 80.dp)
            .clip(ThumbShape)
            .background(p.glassStrong),
    ) {
        if (info != null) {
            AsyncImage(
                model = info.thumbUrl.ifEmpty { info.coverUrl },
                contentDescription = info.title,
                contentScale = ContentScale.Crop,
                modifier = Modifier.matchParentSize(),
            )
        }
    }
}

private val EpisodeShape = RoundedCornerShape(10.dp)

@Composable
private fun EpisodeRow(episode: VideoFile, status: String, watched: Boolean, current: Boolean, onPlay: () -> Unit) {
    val p = LocalPalette.current
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .fillMaxWidth()
            .focusRing(EpisodeShape)
            .clip(EpisodeShape)
            .background(if (current) p.glassStrong else androidx.compose.ui.graphics.Color.Transparent)
            .clickable(onClickLabel = "Watch", onClick = onPlay)
            .padding(horizontal = 8.dp, vertical = 8.dp),
    ) {
        Icon(
            if (watched) Icons.Filled.CheckCircle else Icons.Filled.PlayArrow,
            contentDescription = null,
            tint = if (watched) p.ok else p.primary,
            modifier = Modifier.size(18.dp),
        )
        Spacer(Modifier.width(10.dp))
        Text(
            remember(episode.name) { episodeLabel(episode.name) }, color = if (watched) p.muted else p.text, fontSize = 13.sp,
            maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
        )
        if (status.isNotEmpty()) {
            Spacer(Modifier.width(8.dp))
            Text(status, color = if (watched) p.ok else p.primary, fontSize = 12.sp)
        }
        Spacer(Modifier.width(8.dp))
        Text(formatBytes(episode.size), color = p.muted, fontSize = 12.sp)
    }
}

@Composable
private fun AnimeDetails(releaseName: String, vm: AppViewModel) {
    val p = LocalPalette.current
    val state by remember(releaseName) { vm.detailsFor(releaseName) }.collectAsStateWithLifecycle()
    Column(Modifier.padding(top = 12.dp)) {
        HorizontalDivider(color = p.edge)
        Spacer(Modifier.height(12.dp))
        when (val s = state) {
            DetailsState.Loading -> Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(18.dp), color = p.primary, strokeWidth = 2.dp)
                Spacer(Modifier.width(10.dp))
                Hint("Looking up on AniList…")
            }
            is DetailsState.Found -> InfoView(s.info)
            is DetailsState.NotFound -> Hint("AniList doesn't know \"${s.query}\".")
            is DetailsState.Failed -> Hint(s.message, color = p.error)
        }
        val query = when (val s = state) {
            is DetailsState.Found -> s.query
            is DetailsState.NotFound -> s.query
            is DetailsState.Failed -> s.query
            DetailsState.Loading -> ""
        }
        if (state !is DetailsState.Loading) LookupRow(query) { vm.lookup(releaseName, it) }
    }
}

@Composable
private fun InfoView(info: AnimeInfo) {
    val p = LocalPalette.current
    val context = LocalContext.current
    var showAll by remember { mutableStateOf(false) }
    Row {
        Column(Modifier.weight(1f)) {
            Text(info.title, color = p.text, fontSize = 20.sp, fontWeight = FontWeight.Light, lineHeight = 24.sp)
            val subtitle = listOf(info.english, info.native).filter { it.isNotEmpty() && it != info.title }
            if (subtitle.isNotEmpty()) Text(subtitle.joinToString(" · "), color = p.muted, fontSize = 12.sp)
            Spacer(Modifier.height(8.dp))
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                info.score?.let { Chip("★ $it%", p.warn) }
                if (info.format.isNotEmpty()) Chip(info.format)
                info.episodes?.let { Chip("$it episodes") }
                if (info.season.isNotEmpty()) Chip(info.season)
                if (info.status.isNotEmpty()) Chip(info.status)
                if (info.studio.isNotEmpty()) Chip(info.studio)
                if (info.nextEpisode != null && info.nextEpisodeIn != null) {
                    Chip("Ep ${info.nextEpisode} in ${formatWait(info.nextEpisodeIn)}", p.ok)
                }
            }
        }
    }
    if (info.genres.isNotEmpty()) {
        Spacer(Modifier.height(10.dp))
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            info.genres.forEach { Chip(it, p.primary) }
        }
    }
    if (info.synopsis.isNotEmpty()) {
        Spacer(Modifier.height(10.dp))
        Text(
            info.synopsis, color = p.muted, fontSize = 13.sp, lineHeight = 19.sp,
            maxLines = if (showAll) Int.MAX_VALUE else 5, overflow = TextOverflow.Ellipsis,
        )
        if (info.synopsis.length > 300) {
            Text(
                if (showAll) "Show less" else "Read more",
                color = p.primary, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier
                    .padding(top = 4.dp)
                    .focusRing(RoundedCornerShape(8.dp))
                    .clip(RoundedCornerShape(8.dp))
                    .clickable { showAll = !showAll }
                    .padding(horizontal = 4.dp, vertical = 2.dp),
            )
        }
    }
    Spacer(Modifier.height(12.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (info.url.isNotEmpty()) {
            PillButton("Open on AniList", { context.openUrl(info.url) }, compact = true)
        }
        if (info.malUrl.isNotEmpty()) {
            PillButton("Open on MyAnimeList", { context.openUrl(info.malUrl) }, compact = true)
        }
    }
}

@Composable
private fun LookupRow(initial: String, onLookup: (String) -> Unit) {
    val p = LocalPalette.current
    var text by remember(initial) { mutableStateOf(initial) }
    Spacer(Modifier.height(12.dp))
    Hint("Not the right show?", Modifier.padding(bottom = 6.dp))
    Row(verticalAlignment = Alignment.CenterVertically) {
        KeyboardOnSelect(Modifier.weight(1f)) { fieldModifier ->
            OutlinedTextField(
                value = text,
                onValueChange = { text = it },
                singleLine = true,
                shape = RoundedCornerShape(50),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { if (text.isNotBlank()) onLookup(text.trim()) }),
                colors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = p.primary, unfocusedBorderColor = p.edgeStrong,
                    focusedContainerColor = p.field, unfocusedContainerColor = p.field,
                    focusedTextColor = p.text, unfocusedTextColor = p.text, cursorColor = p.primary,
                ),
                modifier = fieldModifier,
            )
        }
        Spacer(Modifier.width(8.dp))
        Box { PillButton("Look up", { if (text.isNotBlank()) onLookup(text.trim()) }, compact = true) }
    }
}

private fun android.content.Context.openUrl(url: String) {
    runCatching {
        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }.onFailure {
        // Most TVs have no web browser
        android.widget.Toast.makeText(this, "No web browser on this device", android.widget.Toast.LENGTH_SHORT).show()
    }
}
