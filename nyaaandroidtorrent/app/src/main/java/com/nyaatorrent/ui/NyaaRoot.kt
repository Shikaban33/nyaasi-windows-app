package com.nyaatorrent.ui

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DarkMode
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.LightMode
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.remember
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.data.SearchResult
import com.nyaatorrent.ui.components.MoonMark
import com.nyaatorrent.ui.components.focusRing
import com.nyaatorrent.ui.screens.DownloadsScreen
import com.nyaatorrent.ui.screens.EasterEggLayer
import com.nyaatorrent.ui.screens.FavoritesScreen
import com.nyaatorrent.ui.screens.HomeScreen
import com.nyaatorrent.ui.screens.PlayerScreen
import com.nyaatorrent.ui.screens.SearchScreen
import com.nyaatorrent.ui.screens.SettingsScreen
import com.nyaatorrent.ui.screens.rememberEasterEgg
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette
import com.nyaatorrent.ui.theme.NyaaTheme
import com.nyaatorrent.ui.theme.SkyBackground

private val PAGE_ICONS = mapOf(
    Page.HOME to Icons.Filled.Home,
    Page.SEARCH to Icons.Filled.Search,
    Page.FAVORITES to Icons.Filled.Favorite,
    Page.DOWNLOADS to Icons.Filled.Download,
    Page.SETTINGS to Icons.Filled.Settings,
)

/** Actions the result cards need, shared by Search and Favorites. */
class CardActions(
    val onWatch: (SearchResult) -> Unit,
    val onDownload: (SearchResult) -> Unit,
    val onToggleFavorite: (SearchResult) -> Unit,
)

@Composable
fun NyaaRoot(vm: AppViewModel) {
    val settings by vm.settings.collectAsStateWithLifecycle()
    val player by vm.player.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val egg = rememberEasterEgg()

    // Android 13+: ask once for the notification that shows download progress
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    val actions = CardActions(
        onWatch = vm::watch,
        onDownload = { result ->
            if (Build.VERSION.SDK_INT >= 33 &&
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
            ) {
                notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
            vm.download(result)
            vm.page.value = Page.DOWNLOADS
        },
        onToggleFavorite = vm::toggleFavorite,
    )

    // "Interface size" setting: scale every dp and sp (text keeps the system font size on top)
    val base = LocalDensity.current
    val density = remember(base, settings.uiScale) {
        Density(base.density * settings.uiScale / 100f, base.fontScale)
    }
    CompositionLocalProvider(LocalDensity provides density) {
        NyaaTheme(settings.dark) {
            Box(Modifier.fillMaxSize()) {
                SkyBackground(plain = settings.liteMode)
                val controller = player
                if (controller != null) {
                    // A new player gets a new screen: the video view is bound to its
                    // player once (AndroidView factory), so reusing it would show the old one
                    key(controller) {
                        PlayerScreen(controller, settings, onClose = vm::closePlayer)
                    }
                } else {
                    MainLayout(vm, actions, onMoonTap = egg::tap)
                }
                EasterEggLayer(egg)
            }
        }
    }
}

@Composable
private fun MainLayout(vm: AppViewModel, actions: CardActions, onMoonTap: () -> Unit) {
    val page by vm.page.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val isTv = LocalIsTv.current
    // Lite mode has no Home page (it's all AniList): Search is the start page
    val lite = settings.liteMode
    val pages = if (lite) Page.entries - Page.HOME else Page.entries
    val startPage = if (lite) Page.SEARCH else Page.HOME
    val downloadCount = vm.downloads.collectAsStateWithLifecycle().value.size
    LaunchedEffect(lite, page) {
        if (lite && page == Page.HOME) vm.page.value = Page.SEARCH
    }
    BackHandler(enabled = page != startPage) { vm.page.value = startPage }

    BoxWithConstraints(Modifier.fillMaxSize().safeDrawingPadding()) {
        val wide = isTv || maxWidth >= 720.dp
        val content: @Composable (Modifier) -> Unit = { modifier ->
            AnimatedContent(
                targetState = page,
                transitionSpec = {
                    if (lite) EnterTransition.None togetherWith ExitTransition.None
                    else fadeIn() togetherWith fadeOut()
                },
                label = "page",
                modifier = modifier,
            ) { target ->
                when (target) {
                    Page.HOME -> HomeScreen(vm, showBrand = !wide, onMoonTap = onMoonTap)
                    Page.SEARCH -> SearchScreen(vm, actions)
                    Page.FAVORITES -> FavoritesScreen(vm, actions)
                    Page.DOWNLOADS -> DownloadsScreen(vm)
                    Page.SETTINGS -> SettingsScreen(vm)
                }
            }
        }
        if (wide) {
            Row(Modifier.fillMaxSize()) {
                Sidebar(vm, page, pages, downloadCount, onMoonTap)
                content(Modifier.weight(1f).fillMaxHeight())
            }
        } else {
            Column(Modifier.fillMaxSize()) {
                content(Modifier.weight(1f).fillMaxWidth())
                BottomBar(page, pages, downloadCount) { vm.page.value = it }
            }
        }
    }
}

@Composable
private fun Sidebar(vm: AppViewModel, page: Page, pages: List<Page>, downloadCount: Int, onMoonTap: () -> Unit) {
    val p = LocalPalette.current
    val settings by vm.settings.collectAsStateWithLifecycle()
    // Scrolls when a big interface size makes it taller than the screen
    BoxWithConstraints(Modifier.width(220.dp).fillMaxHeight().background(p.glass)) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight)
                .padding(horizontal = 14.dp, vertical = 22.dp),
            verticalArrangement = Arrangement.SpaceBetween,
        ) {
            Column {
                Row(
                    Modifier.fillMaxWidth().padding(bottom = 26.dp),
                    horizontalArrangement = Arrangement.Center,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    MoonMark(22.dp, Modifier.clickable(onClick = onMoonTap))
                    Spacer(Modifier.width(10.dp))
                    Text("NyaaTorrent", color = p.text, fontSize = 19.sp, fontWeight = FontWeight.Light)
                }
                pages.forEach { entry ->
                    val label = if (entry == Page.DOWNLOADS && downloadCount > 0) "${entry.label} ($downloadCount)" else entry.label
                    NavItem(label, PAGE_ICONS.getValue(entry), entry == page) { vm.page.value = entry }
                }
            }
            NavItem(
                if (settings.dark) "Dawn" else "Night",
                if (settings.dark) Icons.Filled.LightMode else Icons.Filled.DarkMode,
                active = false,
            ) { vm.updateSettings { it.copy(dark = !it.dark) } }
        }
    }
}

@Composable
private fun NavItem(label: String, icon: ImageVector, active: Boolean, onClick: () -> Unit) {
    val p = LocalPalette.current
    val shape = RoundedCornerShape(14.dp)
    Row(
        Modifier
            .padding(vertical = 3.dp)
            .fillMaxWidth()
            .focusRing(shape, grow = 1.02f)
            .clip(shape)
            .background(if (active) p.glassStrong else androidx.compose.ui.graphics.Color.Transparent)
            .clickable(onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, tint = if (active) p.primary else p.muted, modifier = Modifier.size(20.dp))
        Spacer(Modifier.width(12.dp))
        Text(label, color = if (active) p.text else p.muted, fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
    }
}

@Composable
private fun BottomBar(page: Page, pages: List<Page>, downloadCount: Int, onSelect: (Page) -> Unit) {
    val p = LocalPalette.current
    NavigationBar(
        containerColor = p.popup.copy(alpha = 0.92f),
        tonalElevation = 0.dp,
        windowInsets = WindowInsets(0, 0, 0, 0), // the layout already keeps clear of system bars
        modifier = Modifier.height(72.dp),
    ) {
        pages.forEach { entry ->
            NavigationBarItem(
                selected = entry == page,
                onClick = { onSelect(entry) },
                icon = {
                    if (entry == Page.DOWNLOADS && downloadCount > 0) {
                        BadgedBox(badge = { androidx.compose.material3.Badge { Text("$downloadCount") } }) {
                            Icon(PAGE_ICONS.getValue(entry), entry.label)
                        }
                    } else {
                        Icon(PAGE_ICONS.getValue(entry), entry.label)
                    }
                },
                label = { Text(entry.label, fontSize = 11.sp, maxLines = 1) },
                colors = NavigationBarItemDefaults.colors(
                    selectedIconColor = p.onPrimary,
                    indicatorColor = p.primary,
                    selectedTextColor = p.text,
                    unselectedIconColor = p.muted,
                    unselectedTextColor = p.muted,
                ),
            )
        }
    }
}
