package com.nyaatorrent.data

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.File

/** Where you stopped in a torrent (or a downloaded folder). */
@Serializable
data class WatchProgress(
    val key: String,
    val title: String,
    val episodeName: String,
    val episodePath: String,
    val positionMs: Long,
    val durationMs: Long,
    val updatedAt: Long = System.currentTimeMillis(),
) {
    /** Close enough to the end (credits) to count as watched. */
    val isFinished: Boolean
        get() = durationMs > 0 && positionMs >= durationMs - maxOf(90_000L, durationMs / 20)
}

@Serializable
private data class LibraryFile(
    val favorites: List<SearchResult> = emptyList(),
    val history: Map<String, List<WatchProgress>> = emptyMap(),
)

/** Favorites and watch history, saved as JSON in the app's private storage. */
class Library(context: Context) {
    private val file = File(context.filesDir, "library.json")
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = false }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val _favorites = MutableStateFlow<List<SearchResult>>(emptyList())
    val favorites: StateFlow<List<SearchResult>> = _favorites.asStateFlow()

    // key -> progress per episode (most recent first)
    private val _history = MutableStateFlow<Map<String, List<WatchProgress>>>(emptyMap())
    val history: StateFlow<Map<String, List<WatchProgress>>> = _history.asStateFlow()

    init {
        runCatching { json.decodeFromString(LibraryFile.serializer(), file.readText()) }.onSuccess {
            _favorites.value = it.favorites
            _history.value = it.history
        }
    }

    fun isFavorite(key: String) = _favorites.value.any { it.key == key }

    fun toggleFavorite(result: SearchResult) {
        _favorites.update { list ->
            if (list.any { it.key == result.key }) list.filterNot { it.key == result.key }
            else listOf(result) + list
        }
        save()
    }

    /** The episode watched most recently in this torrent. */
    fun lastWatched(key: String): WatchProgress? = _history.value[key]?.firstOrNull()

    fun progressFor(key: String, episodePath: String): WatchProgress? =
        _history.value[key]?.firstOrNull { it.episodePath == episodePath }

    fun saveProgress(progress: WatchProgress) {
        _history.update { all ->
            val episodes = all[progress.key].orEmpty().filterNot { it.episodePath == progress.episodePath }
            all + (progress.key to (listOf(progress) + episodes).take(200))
        }
        save()
    }

    /** "Last watched: Episode 05 at 12:34" for a result card. */
    fun watchInfo(key: String): String {
        val p = lastWatched(key) ?: return ""
        val name = episodeLabel(p.episodeName)
        return if (p.isFinished) "Watched: $name"
        else "Last watched: $name at ${formatTime(p.positionMs)}"
    }

    private fun save() {
        scope.launch {
            synchronized(file) {
                // Snapshot inside the lock: saves can run out of order on the IO pool,
                // and an older snapshot written last would lose the newest progress
                val snapshot = LibraryFile(_favorites.value, _history.value)
                runCatching {
                    val tmp = File(file.parentFile, file.name + ".tmp")
                    tmp.writeText(json.encodeToString(LibraryFile.serializer(), snapshot))
                    tmp.renameTo(file)
                }
            }
        }
    }
}

fun formatTime(ms: Long): String {
    val total = (ms / 1000).coerceAtLeast(0)
    val h = total / 3600
    val m = total % 3600 / 60
    val s = total % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
}

fun formatBytes(bytes: Long): String = when {
    bytes >= 1L shl 30 -> "%.2f GB".format(bytes / (1L shl 30).toDouble())
    bytes >= 1L shl 20 -> "%.1f MB".format(bytes / (1L shl 20).toDouble())
    bytes >= 1L shl 10 -> "%.0f KB".format(bytes / 1024.0)
    else -> "$bytes B"
}
