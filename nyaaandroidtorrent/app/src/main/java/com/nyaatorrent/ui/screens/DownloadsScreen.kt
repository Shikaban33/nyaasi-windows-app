package com.nyaatorrent.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Movie
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.Icon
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.nyaatorrent.data.formatBytes
import com.nyaatorrent.torrent.DownloadItem
import com.nyaatorrent.torrent.DownloadState
import com.nyaatorrent.torrent.DownloadedFile
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.GlassCard
import com.nyaatorrent.ui.components.Hint
import com.nyaatorrent.ui.components.MoonProgress
import com.nyaatorrent.ui.components.PageTitle
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.components.SectionTitle
import com.nyaatorrent.ui.theme.LocalPalette

@Composable
fun DownloadsScreen(vm: AppViewModel) {
    val p = LocalPalette.current
    val items by vm.downloads.collectAsStateWithLifecycle()
    val files by vm.downloadedFiles.collectAsStateWithLifecycle()
    var removing by remember { mutableStateOf<DownloadItem?>(null) }
    var deleting by remember { mutableStateOf<DownloadedFile?>(null) }
    LaunchedEffect(Unit) { vm.refreshDownloadedFiles() }

    LazyColumn(
        Modifier.fillMaxSize(),
        contentPadding = PaddingValues(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item { PageTitle("Downloads") }
        if (items.isNotEmpty()) item { SectionTitle("In progress", trailing = "${items.size}") }
        items(items, key = { it.key }) { item ->
            DownloadRow(
                item,
                onPause = { vm.pauseDownload(item.key) },
                onResume = { vm.resumeDownload(item.key) },
                onWatch = { vm.watchDownload(item) },
                onRemove = { removing = item },
            )
        }
        item { SectionTitle("Downloaded", trailing = if (files.isEmpty()) null else "${files.size}") }
        if (files.isEmpty()) item { Hint("Finished downloads show up here, ready to watch.") }
        items(files, key = { it.file.path }) { file ->
            GlassCard(Modifier.fillMaxWidth()) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(
                        if (file.file.isDirectory) Icons.Filled.Folder else Icons.Filled.Movie, null,
                        tint = p.primary, modifier = Modifier.padding(end = 12.dp),
                    )
                    Column(Modifier.weight(1f)) {
                        Text(
                            file.file.name, color = p.text, fontWeight = FontWeight.SemiBold, fontSize = 14.sp,
                            maxLines = 2, overflow = TextOverflow.Ellipsis,
                        )
                        Hint(formatBytes(file.sizeBytes))
                    }
                }
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (file.hasVideo) {
                        PillButton("Watch", { vm.watchLocal(file.file) }, kind = ButtonKind.PRIMARY,
                            icon = Icons.Filled.PlayArrow, compact = true)
                    }
                    PillButton("Delete", { deleting = file }, kind = ButtonKind.DANGER, icon = Icons.Filled.Delete, compact = true)
                }
            }
        }
        item {
            Hint(
                "Saved in ${vm.downloadDir.absolutePath}",
                Modifier.padding(top = 8.dp),
                color = p.faint,
            )
        }
    }

    removing?.let { item ->
        var alsoFiles by remember { mutableStateOf(false) }
        AlertDialog(
            onDismissRequest = { removing = null },
            title = { Text("Remove download?") },
            text = {
                Column {
                    Text(item.name, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(alsoFiles, { alsoFiles = it }, colors = CheckboxDefaults.colors(checkedColor = p.primary))
                        Text("Also delete the downloaded files")
                    }
                }
            },
            confirmButton = {
                TextButton({ vm.removeDownload(item.key, alsoFiles); removing = null }) { Text("Remove", color = p.error) }
            },
            dismissButton = { TextButton({ removing = null }) { Text("Cancel") } },
            containerColor = p.popup,
        )
    }
    deleting?.let { file ->
        AlertDialog(
            onDismissRequest = { deleting = null },
            title = { Text("Delete from this device?") },
            text = { Text(file.file.name, maxLines = 3, overflow = TextOverflow.Ellipsis) },
            confirmButton = {
                TextButton({ vm.deleteDownloadedFile(file.file); deleting = null }) { Text("Delete", color = p.error) }
            },
            dismissButton = { TextButton({ deleting = null }) { Text("Cancel") } },
            containerColor = p.popup,
        )
    }
}

@Composable
private fun DownloadRow(
    item: DownloadItem,
    onPause: () -> Unit,
    onResume: () -> Unit,
    onWatch: () -> Unit,
    onRemove: () -> Unit,
) {
    val p = LocalPalette.current
    GlassCard(Modifier.fillMaxWidth()) {
        Text(item.name, color = p.text, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
        Spacer(Modifier.height(10.dp))
        MoonProgress(item.progress)
        Spacer(Modifier.height(6.dp))
        val percent = "%.1f%%".format(item.progress * 100)
        val (status, color) = when (item.state) {
            DownloadState.METADATA -> "Getting torrent info… · ${item.peers} peers" to p.muted
            DownloadState.CHECKING -> "Checking files… $percent" to p.muted
            DownloadState.DOWNLOADING ->
                "$percent of ${formatBytes(item.totalBytes)} · ${formatBytes(item.speedBytes)}/s · ${item.peers} peers" to p.primary
            DownloadState.QUEUED -> "Waiting for a free download slot · $percent" to p.muted
            DownloadState.PAUSED -> "Paused · $percent" to p.warn
            DownloadState.WAITING_FOR_WIFI -> "Waiting for Wi-Fi · $percent" to p.warn
            DownloadState.DONE -> "Done" to p.ok
            DownloadState.ERROR -> item.error to p.error
        }
        Hint(status, color = color)
        Spacer(Modifier.height(10.dp))
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (item.state != DownloadState.METADATA && item.state != DownloadState.ERROR) {
                PillButton("Watch", onWatch, kind = ButtonKind.PRIMARY, icon = Icons.Filled.PlayArrow, compact = true)
            }
            if (item.state == DownloadState.PAUSED) {
                PillButton("Resume", onResume, icon = Icons.Filled.PlayArrow, compact = true)
            } else if (item.state != DownloadState.ERROR) {
                PillButton("Pause", onPause, icon = Icons.Filled.Pause, compact = true)
            }
            PillButton("Remove", onRemove, kind = ButtonKind.DANGER, icon = Icons.Filled.Delete, compact = true)
        }
    }
}
