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
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.libtorrent4j.TorrentFlags
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentInfo
import org.libtorrent4j.TorrentStatus
import org.libtorrent4j.swig.torrent_info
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
internal data class SavedDownload(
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
 *
 * Every libtorrent call on the downloads' handles runs under this object's
 * lock ([poll], [addToSession], the removal in [remove]): a handle removed
 * from libtorrent on one thread while another reads its metadata would use
 * freed native memory (SIGSEGV, which no catch stops).
 */
class DownloadManager(
    private val context: Context,
    private val engine: TorrentEngine,
    private val settings: SettingsStore,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val listFile = File(context.filesDir, "downloads.json")
    private val saved = ConcurrentHashMap<String, SavedDownload>()
    private val handles = ConcurrentHashMap<String, TorrentHandle>()
    private val metaDir = File(engine.downloadDir, StreamSession.METADATA_DIR)
    /** Downloads being watched: kept in the session after they finish (see [setWatched]). */
    private val watched = ConcurrentHashMap.newKeySet<String>()
    /** The torrent's root file/folder name on disk, once it has metadata (see [scanFiles]). */
    private val rootNames = ConcurrentHashMap<String, String>()
    /** When each download was last (re)added to libtorrent: [poll] retries the ones missing. */
    private val lastAddAttempt = ConcurrentHashMap<String, Long>()
    /** Why a download isn't in libtorrent ([BUSY]: a stream has the torrent). */
    private val addErrors = ConcurrentHashMap<String, String>()
    /** When a torrent libtorrent stopped with an error (disk full...) is tried again. */
    private val errorRetryAt = ConcurrentHashMap<String, Long>()

    private val _items = MutableStateFlow<List<DownloadItem>>(emptyList())
    val items: StateFlow<List<DownloadItem>> = _items.asStateFlow()

    private val _files = MutableStateFlow<List<DownloadedFile>>(emptyList())
    val files: StateFlow<List<DownloadedFile>> = _files.asStateFlow()

    val downloadDir: File get() = engine.downloadDir

    init {
        scope.launch {
            runCatching {
                decodeSavedDownloads(listFile.readText())
            }.getOrDefault(emptyList()).forEach { saved[torrentKey(it.magnet)] = it }
            if (saved.isNotEmpty()) {
                saved.values.forEach { addToSession(it) }
                startService()
            }
            // A poll first: it notes the torrents' names on disk, which scanFiles()
            // needs to keep unfinished downloads off the "downloaded" list
            runCatching { poll() }
            runCatching { scanFiles() }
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
        get() = _items.value.any { it.state in ACTIVE_STATES }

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
        // Gone from the list at once; libtorrent work happens off the main thread
        _items.update { list -> list.filterNot { it.key == key } }
        scope.launch {
            // Under the lock: poll() may be reading this torrent's metadata right now
            synchronized(this@DownloadManager) {
                handles.remove(key)?.let { engine.remove(it, deleteFiles) }
                forget(key)
                File(metaDir, "$key.torrent").delete()
            }
            delay(500) // let libtorrent delete the files first
            runCatching { scanFiles() }
            runCatching { poll() }
        }
    }

    fun deleteFile(file: File) {
        scope.launch {
            file.deleteRecursively()
            runCatching { scanFiles() }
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
        scope.launch { runCatching { scanFiles() } }
    }

    private fun scanFiles() {
        val entries = engine.downloadDir.listFiles()
            ?.filter { it.name != StreamSession.METADATA_DIR }
            ?.sortedByDescending { it.lastModified() }
            .orEmpty()
        // Files of unfinished downloads aren't "downloaded" yet. On disk they carry
        // the torrent's own name, which often differs from the Nyaa release name.
        // No libtorrent calls here (see the class comment): poll() notes the names
        val active = saved.keys.flatMap { listOfNotNull(saved[it]?.name, rootNames[it]) }.toSet()
        _files.value = entries.filter { it.name !in active }.map { f ->
            val walk = if (f.isDirectory) f.walkTopDown().filter { it.isFile }.toList() else listOf(f)
            DownloadedFile(f, walk.sumOf { it.length() }, walk.any { isVideoName(it.name) })
        }
    }

    private fun addToSession(entry: SavedDownload) {
        val key = torrentKey(entry.magnet)
        // A copy of this torrent removed a moment ago (removed and added again)
        // must be gone first. Sleeps a few seconds at most: outside the lock
        runCatching { engine.awaitRemoved(entry.magnet) }
        synchronized(this) {
            lastAddAttempt[key] = System.currentTimeMillis()
            if (!saved.containsKey(key)) return // removed meanwhile
            if (handles[key]?.isValid == true) return
            handles.remove(key)
            // A stream (the player, or a warm torrent) has this torrent in the stream
            // folder. Sharing it would download into the cache with only the episode
            // wanted, call it done after that episode, and the stream closing would
            // remove it: add it once the stream lets go (poll() retries)
            if (runCatching { engine.find(entry.magnet) }.getOrNull() != null) {
                addErrors[key] = BUSY
                return
            }
            runCatching {
                val metadata = TorrentEngine.loadMetadata(File(metaDir, "$key.torrent"))
                handles[key] = engine.add(entry.magnet, engine.downloadDir, metadata, paused = entry.userPaused, reuse = false)
                addErrors.remove(key)
            }.onFailure { addErrors[key] = "Could not add the torrent: ${it.message}" }
        }
    }

    /** Drop what's known about a download that left (finished or removed). */
    private fun forget(key: String) {
        rootNames.remove(key)
        lastAddAttempt.remove(key)
        addErrors.remove(key)
        errorRetryAt.remove(key)
    }

    /**
     * The torrent's metadata as a copy of our own. handle.torrentFile() only
     * points into libtorrent's torrent and dies with it. Call under the lock.
     */
    private fun ownedInfo(handle: TorrentHandle): TorrentInfo? = runCatching {
        handle.torrentFile()?.let { TorrentInfo(torrent_info(it.swig())) }
    }.getOrNull()

    private fun isMetered(): Boolean {
        val cm = ContextCompat.getSystemService(context, ConnectivityManager::class.java)
        return cm?.isActiveNetworkMetered ?: false
    }

    @Synchronized // from the poll loop and after add/pause/remove
    private fun poll() {
        if (saved.isEmpty()) {
            // Nothing to do (the usual case): no network or libtorrent calls each second
            if (_items.value.isNotEmpty()) _items.value = emptyList()
            return
        }
        val waitForWifi = settings.current.wifiOnlyDownloads && isMetered()
        val limit = settings.current.maxDownloads.coerceAtLeast(1)
        val now = System.currentTimeMillis()
        var running = 0
        var finishedAny = false
        // Oldest first: they get the download slots, the rest wait their turn
        val items = saved.entries.sortedBy { it.value.added }.map { (key, entry) ->
            var handle = handles[key]?.takeIf { runCatching { it.isValid }.getOrDefault(false) }
            if (handle == null) {
                // Not in libtorrent (a stream had it, adding failed, or it was removed
                // under us): try again every few seconds instead of failing for good
                if (now - (lastAddAttempt[key] ?: 0L) >= RETRY_ADD_MS) {
                    addToSession(entry)
                    handle = handles[key]?.takeIf { it.isValid }
                }
                if (handle == null) {
                    val error = addErrors[key]
                    return@map if (error == BUSY) {
                        DownloadItem(key, entry.name, entry.magnet, DownloadState.QUEUED)
                    } else {
                        DownloadItem(key, entry.name, entry.magnet, DownloadState.ERROR, error = error ?: "Torrent stopped")
                    }
                }
            }
            val st = runCatching { handle.status() }.getOrNull()
                ?: return@map DownloadItem(key, entry.name, entry.magnet, DownloadState.ERROR, error = "Torrent stopped")
            val finished = st.isFinished || st.isSeeding
            // libtorrent stops a torrent on a disk error (storage full, file gone):
            // show it, and clear it now and then so it carries on once fixed
            val torrentError = runCatching { st.errorCode() }.getOrNull()?.takeIf { it.isError }
            // Resuming a torrent with an error just hits it again: leave it alone
            // until the error is cleared (then it is resumed below)
            var leaveAlone = false
            if (torrentError != null) {
                val retryAt = errorRetryAt[key]
                if (retryAt != null && now >= retryAt) {
                    runCatching { handle.swig().clear_error() }
                    errorRetryAt[key] = now + ERROR_RETRY_MS
                } else {
                    if (retryAt == null) errorRetryAt[key] = now + ERROR_RETRY_MS
                    leaveAlone = true
                }
            } else {
                errorRetryAt.remove(key)
            }
            // A download being streamed must keep downloading: pausing it (user
            // pause, Wi-Fi only, no free slot) would leave the player buffering forever
            val streaming = key in watched
            val slot = decideSlot(streaming, entry.userPaused, waitForWifi, finished, running, limit)
            val queued = slot.queued
            val shouldRun = slot.shouldRun
            if (shouldRun && !finished) running++
            // Only when it changes: pause/resume every second is needless libtorrent work
            val paused = runCatching { st.flags().and_(TorrentFlags.PAUSED).non_zero() }.getOrNull()
            if (!leaveAlone && (paused == null || paused == shouldRun)) {
                runCatching { if (shouldRun) handle.resume() else handle.pause() }
            }
            if (st.hasMetadata() && !rootNames.containsKey(key)) {
                ownedInfo(handle)?.let { info ->
                    TorrentEngine.saveMetadata(info, File(metaDir, "$key.torrent"))
                    runCatching { info.name() }.getOrNull()?.takeIf { it.isNotEmpty() }?.let { rootNames[key] = it }
                }
            }
            val state = downloadStateOf(
                finished = finished,
                hasError = torrentError != null,
                userPaused = entry.userPaused,
                streaming = streaming,
                waitForWifi = waitForWifi,
                queued = queued,
            ) {
                when {
                    st.state() == TorrentStatus.State.DOWNLOADING_METADATA -> DownloadState.METADATA
                    st.state() == TorrentStatus.State.CHECKING_FILES ||
                        st.state() == TorrentStatus.State.CHECKING_RESUME_DATA -> DownloadState.CHECKING
                    else -> DownloadState.DOWNLOADING
                }
            }
            if (state == DownloadState.DONE) finishedAny = true
            DownloadItem(
                key = key,
                // status().name() is empty in libtorrent 2 unless asked for: the
                // root name from the metadata, else the Nyaa name
                name = rootNames[key]
                    ?: runCatching { handle.getName() }.getOrNull()?.ifBlank { null }
                    ?: entry.name,
                magnet = entry.magnet,
                state = state,
                progress = st.progress(),
                speedBytes = st.downloadRate().toLong(),
                peers = st.numPeers(),
                seeds = st.numSeeds(),
                totalBytes = st.totalWanted(),
                doneBytes = st.totalWantedDone(),
                error = torrentError?.let { "Download error: ${it.message} (retrying)" }.orEmpty(),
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
                forget(item.key)
            }
            _items.value = _items.value.filterNot { it.state == DownloadState.DONE }
            // A watched finished download stays DONE every second: only write and
            // rescan when something actually left
            if (leaving.isNotEmpty()) {
                persist()
                runCatching { scanFiles() }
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
                    // Write a temp file and rename it: a crash or kill mid-write must
                    // not leave a truncated list (every download forgotten on restart)
                    val tmp = File(listFile.parentFile, listFile.name + ".tmp")
                    tmp.writeText(encodeSavedDownloads(list))
                    if (!tmp.renameTo(listFile)) {
                        listFile.writeText(tmp.readText())
                        tmp.delete()
                    }
                }
            }
        }
    }

    private fun startService() = TorrentService.start(context)

    private companion object {
        val ACTIVE_STATES = setOf(
            DownloadState.METADATA, DownloadState.CHECKING,
            DownloadState.DOWNLOADING, DownloadState.QUEUED, DownloadState.WAITING_FOR_WIFI,
        )
        const val BUSY = "busy"
        const val RETRY_ADD_MS = 5_000L
        const val ERROR_RETRY_MS = 60_000L
    }
}

// ── Pure helpers (unit-tested in DownloadManagerLogicTest) ───────────────────

private val savedDownloadsJson = Json { ignoreUnknownKeys = true }

/** downloads.json: the saved downloads list. */
internal fun encodeSavedDownloads(list: List<SavedDownload>): String =
    savedDownloadsJson.encodeToString(ListSerializer(SavedDownload.serializer()), list)

/** Reads downloads.json (unknown keys ignored); throws on malformed text. */
internal fun decodeSavedDownloads(text: String): List<SavedDownload> =
    savedDownloadsJson.decodeFromString(ListSerializer(SavedDownload.serializer()), text)

/** Whether a download runs now ([shouldRun]) or waits for a free slot ([queued]). */
internal data class SlotDecision(val shouldRun: Boolean, val queued: Boolean)

/**
 * One download's turn in DownloadManager.poll (downloads go oldest first;
 * [running]: how many before it took a slot, [limit]: the "downloads at once"
 * setting). A streamed download always runs, even over the limit.
 */
internal fun decideSlot(
    streaming: Boolean,
    userPaused: Boolean,
    waitForWifi: Boolean,
    finished: Boolean,
    running: Int,
    limit: Int,
): SlotDecision {
    val wanted = streaming || (!userPaused && !waitForWifi)
    val queued = !streaming && wanted && !finished && running >= limit
    return SlotDecision(shouldRun = wanted && !queued, queued = queued)
}

/** The state a download shows; [active] (libtorrent's own state) only when nothing above applies. */
internal fun downloadStateOf(
    finished: Boolean,
    hasError: Boolean,
    userPaused: Boolean,
    streaming: Boolean,
    waitForWifi: Boolean,
    queued: Boolean,
    active: () -> DownloadState,
): DownloadState = when {
    finished -> DownloadState.DONE
    hasError -> DownloadState.ERROR
    userPaused && !streaming -> DownloadState.PAUSED
    waitForWifi && !streaming -> DownloadState.WAITING_FOR_WIFI
    queued -> DownloadState.QUEUED
    else -> active()
}
