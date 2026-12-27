package com.nyaatorrent.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Remove
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.data.PLAYER_ENGINES
import com.nyaatorrent.data.AUDIO_OPTIONS
import com.nyaatorrent.data.BUFFER_OPTIONS_MB
import com.nyaatorrent.data.CACHE_OFF
import com.nyaatorrent.data.CACHE_OPTIONS_GB
import com.nyaatorrent.data.READ_AHEAD_OPTIONS
import com.nyaatorrent.data.SUBTITLE_OPTIONS
import com.nyaatorrent.data.UI_SCALE_NORMAL
import com.nyaatorrent.data.UI_SCALE_OPTIONS
import com.nyaatorrent.data.formatBytes
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.components.CircleIconButton
import com.nyaatorrent.ui.components.GlassCard
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.OptionPicker
import com.nyaatorrent.ui.components.PageTitle
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.SectionTitle
import com.nyaatorrent.ui.components.focusRing
import com.nyaatorrent.ui.theme.LocalPalette

@Composable
fun SettingsScreen(vm: AppViewModel) {
    val p = LocalPalette.current
    val s by vm.settings.collectAsStateWithLifecycle()
    val cacheUsage by vm.cacheUsage.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { vm.refreshCacheUsage() }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(18.dp)
            .widthIn(max = 720.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        PageTitle("Settings")

        SectionTitle("Appearance")
        GlassCard(Modifier.fillMaxWidth()) {
            ToggleRow("Night sky", "Off for the light Dawn theme", s.dark) { on -> vm.updateSettings { it.copy(dark = on) } }
            Spacer(Modifier.height(12.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OptionPicker(
                    "Interface size", s.uiScale, UI_SCALE_OPTIONS, { size -> vm.updateSettings { it.copy(uiScale = size) } },
                    Modifier.weight(1f),
                    display = { if (it == UI_SCALE_NORMAL) "$it% (normal)" else "$it%" },
                )
                Spacer(Modifier.width(8.dp))
                val index = UI_SCALE_OPTIONS.indexOf(s.uiScale)
                CircleIconButton(Icons.Filled.Remove, "Smaller", {
                    UI_SCALE_OPTIONS.getOrNull(index - 1)?.let { size -> vm.updateSettings { it.copy(uiScale = size) } }
                })
                Spacer(Modifier.width(8.dp))
                CircleIconButton(Icons.Filled.Add, "Bigger", {
                    UI_SCALE_OPTIONS.getOrNull(index + 1)?.let { size -> vm.updateSettings { it.copy(uiScale = size) } }
                })
            }
            Spacer(Modifier.height(8.dp))
            Hint("Makes everything bigger or smaller: handy on a TV across the room.")
        }

        SectionTitle("App")
        GlassCard(Modifier.fillMaxWidth()) {
            ToggleRow(
                "Lite mode",
                "Skips everything from AniList (covers, show details, the Home page), the starry background " +
                    "and page animations: less data, memory and battery. Search, watching and downloads work the same.",
                s.liteMode,
            ) { on -> vm.updateSettings { it.copy(liteMode = on) } }
        }

        SectionTitle("Search results")
        GlassCard(Modifier.fillMaxWidth()) {
            ToggleRow(
                "Group by release group",
                "One section per group (SubsPlease, Erai-raws...), each release's qualities on one card. " +
                    "Off: one plain list.",
                s.groupResults,
            ) { on -> vm.setGroupedResults(on) }
            Spacer(Modifier.height(12.dp))
            Text("Hidden release groups", color = p.text)
            if (s.hiddenGroups.isEmpty()) {
                Hint("None. Long-press a group's header or chip (on a TV: its ⋯ button or the menu key) to hide it.")
            } else {
                Hint("Left out of search results. Show one to list it again.")
                for ((key, name) in s.hiddenGroups) {
                    Spacer(Modifier.height(8.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(name, color = p.text, modifier = Modifier.weight(1f))
                        PillButton("Show", { vm.unhideGroup(key) }, compact = true)
                    }
                }
            }
        }

        SectionTitle("Player")
        GlassCard(Modifier.fillMaxWidth()) {
            OptionPicker("Audio language", s.audioLanguage, AUDIO_OPTIONS, { a ->
                vm.updateSettings { it.copy(audioLanguage = a) }
            }, Modifier.fillMaxWidth())
            Spacer(Modifier.height(10.dp))
            OptionPicker("Subtitles", s.subtitleLanguage, SUBTITLE_OPTIONS, { sub ->
                vm.updateSettings { it.copy(subtitleLanguage = sub) }
            }, Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
            Hint("Used when an episode has that language; you can still switch tracks while watching.")
            Spacer(Modifier.height(10.dp))
            ToggleRow("Auto-play next episode", "In a batch, start the next episode when one ends", s.autoPlayNext) { on ->
                vm.updateSettings { it.copy(autoPlayNext = on) }
            }
            Spacer(Modifier.height(10.dp))
            OptionPicker("Video player", s.playerEngine, PLAYER_ENGINES, { e ->
                vm.updateSettings { it.copy(playerEngine = e) }
            }, Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
            Hint("VLC plays nearly every release (10-bit, TrueHD/DTS audio, styled subtitles). Android's player uses less battery but can't play some files. Applies from the next episode you open.")
        }

        SectionTitle("Streaming")
        GlassCard(Modifier.fillMaxWidth()) {
            OptionPicker("Buffer before playback", s.bufferMb, BUFFER_OPTIONS_MB, { mb ->
                vm.updateSettings { it.copy(bufferMb = mb) }
            }, Modifier.fillMaxWidth(), display = { "$it MB" })
            Spacer(Modifier.height(10.dp))
            OptionPicker(
                "Download ahead while playing", s.readAheadSeconds, READ_AHEAD_OPTIONS.values.toList(),
                { sec -> vm.updateSettings { it.copy(readAheadSeconds = sec) } },
                Modifier.fillMaxWidth(),
                display = { v -> READ_AHEAD_OPTIONS.entries.first { it.value == v }.key },
            )
            Spacer(Modifier.height(10.dp))
            OptionPicker("Keep watched episodes", s.cacheGb, CACHE_OPTIONS_GB, vm::setCacheSize,
                Modifier.fillMaxWidth(), display = { if (it == CACHE_OFF) "Off (delete when stopped)" else "Up to $it GB" })
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Hint(
                    if (s.cacheGb == CACHE_OFF) "Stream cache: ${formatBytes(cacheUsage)}"
                    else "Stream cache: ${formatBytes(cacheUsage)} used of ${s.cacheGb} GB",
                    Modifier.weight(1f),
                )
                PillButton("Clear cache", vm::clearStreamCache, compact = true)
            }
            Spacer(Modifier.height(8.dp))
            Hint(
                "A bigger buffer starts a little later but stutters less on slow torrents. " +
                    "Kept episodes replay instantly, even with no seeders; the oldest go first.",
            )
            Spacer(Modifier.height(10.dp))
            ToggleRow(
                "Fast start",
                "Watch gets the episode list from Nyaa instead of waiting for peers, and opening a result's " +
                    "details or episodes connects to its peers and fetches the first few MB, so Watch starts " +
                    "almost at once. Your IP is visible to that torrent's peers, as when watching. " +
                    "Off: nothing happens until you press Watch.",
                s.prewarmTorrents,
            ) { on -> vm.updateSettings { it.copy(prewarmTorrents = on) } }
        }

        SectionTitle("Downloads")
        GlassCard(Modifier.fillMaxWidth()) {
            ToggleRow("Download on Wi-Fi only", "Downloads pause on mobile data (streaming still works)", s.wifiOnlyDownloads) { on ->
                vm.updateSettings { it.copy(wifiOnlyDownloads = on) }
            }
            Spacer(Modifier.height(10.dp))
            OptionPicker("Downloads at once", s.maxDownloads, (1..10).toList(), { n ->
                vm.updateSettings { it.copy(maxDownloads = n) }
            }, Modifier.fillMaxWidth(), display = { it.toString() })
            Hint("The others wait their turn.", color = p.faint)
            Spacer(Modifier.height(8.dp))
            Hint("Saved in ${vm.downloadDir.absolutePath}", color = p.faint)
        }

        SectionTitle("About")
        GlassCard(Modifier.fillMaxWidth()) {
            Text("NyaaTorrent for Android", color = p.text)
            Hint("Search Nyaa, stream while it downloads, details from AniList.")
        }
        Spacer(Modifier.height(16.dp))
    }
}

@Composable
private fun ToggleRow(title: String, subtitle: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    val p = LocalPalette.current
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title, color = p.text)
            Hint(subtitle)
        }
        Switch(
            checked = checked,
            onCheckedChange = onChange,
            colors = SwitchDefaults.colors(checkedTrackColor = p.primary, checkedThumbColor = p.onPrimary),
            modifier = Modifier.focusRing(),
        )
    }
}
