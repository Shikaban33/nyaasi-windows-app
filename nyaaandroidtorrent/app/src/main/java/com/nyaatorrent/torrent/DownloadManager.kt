package com.nyaatorrent.torrent

import android.content.Context
import android.net.ConnectivityManager
import androidx.core.content.ContextCompat
import com.nyaatorrent.data.SettingsStore
import com.nyaatorrent.data.isVideoName
import com.nyaatorrent.data.torrentKey
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentStatus
import java.io.File
import java.util.concurrent.ConcurrentHashMap

enum class DownloadState { METADATA, CHECKING, DOWNLOADING, QUEUED, PAUSED, WAITING_FOR_WIFI, DONE, ERROR }

data class DownloadItem(
    val key: String,
    val name: String,
    val magnet: String,
    val state: DownloadState,
    val progress: Float = 0f,
    val speedBytes: Long = 0,
    val peers: Int = 0,
    val seeds: Int = 0,
    val totalBytes: Long = 0,
    val doneBytes: Long = 0,
    val error: String = "",
)

/** A file or folder in the download folder. */
data class DownloadedFile(val file: File, val sizeBytes: Long, val hasVideo: Boolean)

@Serializable
private data class SavedDownload(
    val magnet: String,
    val name: String,
    val userPaused: Boolean = false,
    /** When it was added: the oldest ones get the download slots. */
    val added: Long = 0,
)

/**
 * Normal (whole-torrent) downloads: kept across app restarts, paused on mobile
 * data when "Wi-Fi only" is on, and kept alive in the background by
 * [TorrentService]. Finished torrents leave the session; their files stay.
 */
class DownloadManager(
    private val context: Context,
    private val engine: TorrentEngine,
    private val settings: SettingsStore,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val listFile = File(context.filesDir, "downloads.json")
    private val json = Json { ignoreUnknownKeys = true }
    private val saved = ConcurrentHashMap<String, SavedDownload>()
    private val handles = ConcurrentHashMap<String, TorrentHandle>()
    private val metaDir = File(engine.downloadDir, StreamSession.METADATA_DIR)
    /** Downloads being watched: kept in the session after they finish (see [setWatched]). */
    private val watched = ConcurrentHashMap.newKeySet<String>()

    private val _items = MutableStateFlow<List<DownloadItem>>(emptyList())
    val items: StateFlow<List<DownloadItem>> = _items.asStateFlow()

    private val _files = MutableStateFlow<List<DownloadedFile>>(emptyList())
    val files: StateFlow<List<DownloadedFile>> = _files.asStateFlow()

    val downloadDir: File get() = engine.downloadDir

    init {
        scope.launch {
            runCatching {
                json.decodeFromString(ListSerializer(SavedDownload.serializer()), listFile.readText())
            }.getOrDefault(emptyList()).forEach { saved[torrentKey(it.magnet)] = it }
            if (saved.isNotEmpty()) {
                saved.values.forEach { addToSession(it) }
                startService()
            }
            scanFiles()
            while (true) {
                // One bad poll (e.g. a torrent removed mid-way, libtorrent throws on
                // invalid handles) must not end the loop or crash the app
                runCatching { poll() }
                delay(1000)
            }
        }
    }

    /** Something is (or will be, once on Wi-Fi) downloading: keep the service running. */
    val hasActive: Boolean
        get() = _items.value.any {
            it.state in setOf(
                DownloadState.METADATA, DownloadState.CHECKING,
                DownloadState.DOWNLOADING, DownloadState.QUEUED, DownloadState.WAITING_FOR_WIFI,
            )
        }

    fun add(magnet: String, name: String) {
        val key = torrentKey(magnet)
        if (saved.containsKey(key)) return
        val entry = SavedDownload(magnet, name, added = System.currentTimeMillis())
        saved[key] = entry
        persist()
        scope.launch {
            addToSession(entry)
            runCatching { poll() }
        }
        startService()
    }

    fun pause(key: String) = setUserPaused(key, true)
    fun resume(key: String) = setUserPaused(key, false)

    private fun setUserPaused(key: String, paused: Boolean) {
        val entry = saved[key] ?: return
        saved[key] = entry.copy(userPaused = paused)
        persist()
        scope.launch { runCatching { poll() } }
        if (!paused) startService()
    }

    fun remove(key: String, deleteFiles: Boolean) {
        saved.remove(key)
        persist()
        handles.remove(key)?.let { engine.remove(it, deleteFiles) }
        File(metaDir, "$key.torrent").delete()
        scope.launch {
            delay(500) // let libtorrent delete the files first
            scanFiles()
            runCatching { poll() }
        }
    }

    fun deleteFile(file: File) {
        scope.launch {
            file.deleteRecursively()
            scanFiles()
        }
    }

    /** The torrent of a running download, so it can be streamed while it downloads. */
    fun handleFor(key: String): TorrentHandle? = handles[key]?.takeIf { it.isValid }

    /**
     * A player is (or stops) streaming this download. A finished download
     * leaves the session, which would cut the stream off: wait until it stops.
     */
    fun setWatched(key: String, on: Boolean) {
        if (on) watched.add(key) else watched.remove(key)
        // On: resume it now (poll keeps watched downloads running). Off: let it leave if done.
        scope.launch { runCatching { poll() } }
    }

    /** Rescan the download folder in the background (walking it is disk work). */
    fun refreshFiles() {
        scope.launch { scanFiles() }
    }

    private fun scanFiles() {
        val entries = engine.downloadDir.listFiles()
            ?.filter { it.name != StreamSession.METADATA_DIR }
            ?.sortedByDescending { it.lastModified() }
            .orEmpty()
        // Files of unfinished downloads aren't "downloaded" yet. On disk they carry
        // the torrent's own name, which often differs from the Nyaa release name.
        val active = handles.keys.mapNotNull { saved[it]?.name }.toSet() +
            handles.values.mapNotNull { handle ->
                // The torrent's root file/folder name (known once it has metadata)
                runCatching { handle.torrentFile()?.name() }.getOrNull()?.takeIf { it.isNotEmpty() }
            }
        _files.value = entries.filter { it.name !in active }.map { f ->
            val walk = if (f.isDirectory) f.walkTopDown().filter { it.isFile }.toList() else listOf(f)
            DownloadedFile(f, walk.sumOf { it.length() }, walk.any { isVideoName(it.name) })
        }
    }

    private fun addToSession(entry: SavedDownload) {
        val key = torrentKey(entry.magnet)
        runCatching {
            val metadata = TorrentEngine.loadMetadata(File(metaDir, "$key.torrent"))
            handles[key] = engine.add(entry.magnet, engine.downloadDir, metadata, paused = entry.userPaused)
        }
    }

    private fun isMetered(): Boolean {
        val cm = ContextCompat.getSystemService(context, ConnectivityManager::class.java)
        return cm?.isActiveNetworkMetered ?: false
    }

    @Synchronized // from the poll loop and after add/pause/remove
    private fun poll() {
        val waitForWifi = settings.current.wifiOnlyDownloads && isMetered()
        val limit = settings.current.maxDownloads.coerceAtLeast(1)
        var running = 0
        var finishedAny = false
        // Oldest first: they get the download slots, the rest wait their turn
        val items = saved.entries.sortedBy { it.value.added }.map { (key, entry) ->
            val handle = handles[key]
            if (handle == null || !handle.isValid) {
                return@map DownloadItem(key, entry.name, entry.magnet, DownloadState.ERROR, error = "Could not add the torrent")
            }
            val st = runCatching { handle.status() }.getOrNull()
                ?: return@map DownloadItem(key, entry.name, entry.magnet, DownloadState.ERROR, error = "Torrent stopped")
            val finished = st.isFinished || st.isSeeding
            // A download being streamed must keep downloading: pausing it (user
            // pause, Wi-Fi only, no free slot) would leave the player buffering forever
            val streaming = key in watched
            val wanted = streaming || (!entry.userPaused && !waitForWifi)
            val queued = !streaming && wanted && !finished && running >= limit
            val shouldRun = wanted && !queued
            if (shouldRun && !finished) running++
            runCatching { if (shouldRun) handle.resume() else handle.pause() }
            if (st.hasMetadata()) {
                // torrentFile() throws if the torrent was removed meanwhile (remove() runs on another thread)
                runCatching { handle.torrentFile() }.getOrNull()
                    ?.let { TorrentEngine.saveMetadata(it, File(metaDir, "$key.torrent")) }
            }
            val state = when {
                finished -> DownloadState.DONE
                entry.userPaused -> DownloadState.PAUSED
                waitForWifi -> DownloadState.WAITING_FOR_WIFI
                queued -> DownloadState.QUEUED
                st.state() == TorrentStatus.State.DOWNLOADING_METADATA -> DownloadState.METADATA
                st.state() == TorrentStatus.State.CHECKING_FILES ||
                    st.state() == TorrentStatus.State.CHECKING_RESUME_DATA -> DownloadState.CHECKING
                else -> DownloadState.DOWNLOADING
            }
            if (state == DownloadState.DONE) finishedAny = true
            DownloadItem(
                key = key,
                name = st.name().ifBlank { entry.name },
                magnet = entry.magnet,
                state = state,
                progress = st.progress(),
                speedBytes = st.downloadRate().toLong(),
                peers = st.numPeers(),
                seeds = st.numSeeds(),
                totalBytes = st.totalWanted(),
                doneBytes = st.totalWantedDone(),
            )
        }
        _items.value = items
        if (finishedAny) {
            // Done: leave the session (no seeding on a phone), keep the files
            // (unless someone is watching it: then once they stop, see setWatched)
            val leaving = items.filter { it.state == DownloadState.DONE && it.key !in watched }
            leaving.forEach { item ->
                saved.remove(item.key)
                handles.remove(item.key)?.let { engine.remove(it, deleteFiles = false) }
            }
            _items.value = _items.value.filterNot { it.state == DownloadState.DONE }
            // A watched finished download stays DONE every second: only write and
            // rescan when something actually left
            if (leaving.isNotEmpty()) {
                persist()
                scanFiles()
            }
        }
    }

    private fun persist() {
        scope.launch {
            synchronized(listFile) {
                // Snapshot inside the lock: writes can run out of order on the IO
                // pool, so an older snapshot written last would undo a newer change
                val list = saved.values.toList()
                runCatching {
                    listFile.writeText(json.encodeToString(ListSerializer(SavedDownload.serializer()), list))
                }
            }
        }
    }

    private fun startService() = TorrentService.start(context)
}
