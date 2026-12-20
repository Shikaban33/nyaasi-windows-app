package com.nyaatorrent.torrent

import android.content.Context
import com.nyaatorrent.data.EXTRA_TRACKERS
import org.libtorrent4j.SessionHandle
import org.libtorrent4j.SessionManager
import org.libtorrent4j.SessionParams
import org.libtorrent4j.SettingsPack
import org.libtorrent4j.swig.settings_pack
import org.libtorrent4j.Sha1Hash
import org.libtorrent4j.TorrentFlags
import org.libtorrent4j.TorrentHandle
import org.libtorrent4j.TorrentInfo
import org.libtorrent4j.Vectors
import org.libtorrent4j.swig.add_torrent_params
import org.libtorrent4j.swig.error_code
import org.libtorrent4j.swig.libtorrent
import org.libtorrent4j.swig.storage_mode_t
import java.io.File
import java.util.concurrent.ConcurrentHashMap

/** The one libtorrent session shared by streams and downloads. */
class TorrentEngine(context: Context) {
    private val manager = SessionManager(false)

    /** Streamed episodes (the stream cache). Android may clear it when storage runs low. */
    val streamDir = File(context.cacheDir, "streams").apply { mkdirs() }

    /** Downloads: app storage that needs no permission (Android/data/com.nyaatorrent/files). */
    val downloadDir = File(context.getExternalFilesDir(null) ?: context.filesDir, "Downloads")
        .apply { mkdirs() }

    @Synchronized
    fun ensureStarted() {
        if (manager.isRunning) return
        val settings = SettingsPack()
            .connectionsLimit(200)
            .activeDownloads(8)
            .activeSeeds(4)
        settings.setDhtBootstrapNodes(DHT_BOOTSTRAP_NODES)
        // Privacy: don't announce what you're watching to everyone on the local
        // network (LSD), and don't open ports on the router (UPnP / NAT-PMP)
        settings.setEnableLsd(false)
        settings.setBoolean(settings_pack.bool_types.enable_upnp.swigValue(), false)
        settings.setBoolean(settings_pack.bool_types.enable_natpmp.swigValue(), false)
        // Keep seeds connected when a torrent has nothing left to download.
        // Streams and warm torrents get there all the time (nothing selected
        // yet, the warm-up pieces or the episode are done), and by default
        // libtorrent then drops every seed and stops connecting to new ones:
        // choosing an episode afterwards waited with 0 peers
        settings.setBoolean(settings_pack.bool_types.close_redundant_connections.swigValue(), false)
        // Plain reads/writes instead of libtorrent 2's memory-mapped files: mmap
        // through Android's shared-storage layer (FUSE, where Downloads live) can
        // crash the system's media service and take the app down with it
        manager.start(SessionParams(settings).apply { setPosixDiskIO() })
    }

    /** Info hash (hex) of a magnet link, as libtorrent sees it. */
    fun infoHash(magnet: String): String {
        val ec = error_code()
        val params = libtorrent.parse_magnet_uri(magnet, ec)
        require(ec.value() == 0) { ec.message() }
        return params.getInfo_hashes().get_best().to_hex()
    }

    fun find(magnet: String): TorrentHandle? {
        ensureStarted()
        val ec = error_code()
        val params = libtorrent.parse_magnet_uri(magnet, ec)
        if (ec.value() != 0) return null
        val handle = manager.find(Sha1Hash(params.getInfo_hashes().get_best())) ?: return null
        return handle.takeIf { it.isValid }
    }

    /**
     * Add a magnet link (or return the torrent if it is already added).
     * With [metadata] (saved earlier) libtorrent can check the data on disk at
     * once, even when no peers are online.
     */
    fun add(
        magnet: String,
        saveDir: File,
        metadata: TorrentInfo? = null,
        paused: Boolean = false,
        /** Start with every file unwanted (streams pick what to download). */
        dontDownload: Boolean = false,
        /** Return the torrent if it's already added; false: fail instead. */
        reuse: Boolean = true,
    ): TorrentHandle {
        awaitRemoved(magnet)
        synchronized(this) {
            ensureStarted()
            find(magnet)?.let {
                check(reuse) { "Already added" }
                return it
            }
            val ec = error_code()
            val params = libtorrent.parse_magnet_uri(magnet, ec)
            require(ec.value() == 0) { ec.message() }
            saveDir.mkdirs()
            params.setSave_path(saveDir.absolutePath)
            params.setStorage_mode(storage_mode_t.storage_mode_sparse)
            val trackers = params.getTrackers()
            val present = trackers.toSet()
            EXTRA_TRACKERS.filterNot { it in present }.forEach { trackers.add(it) }
            params.setTrackers(trackers)
            if (metadata != null) params.set_ti(metadata.swig())
            // Not auto-managed, so libtorrent's queue never pauses it behind our back;
            // magnet params also start paused, which only the queue would undo
            var flags = params.getFlags()
                .and_(TorrentFlags.AUTO_MANAGED.inv())
                .and_(TorrentFlags.PAUSED.inv())
            if (paused) flags = flags.or_(TorrentFlags.PAUSED)
            if (dontDownload) flags = flags.or_(TorrentFlags.DEFAULT_DONT_DOWNLOAD)
            params.setFlags(flags)
            val error = error_code()
            val handle = manager.swig().add_torrent(params, error)
            check(error.value() == 0) { error.message() }
            return TorrentHandle(handle)
        }
    }

    /**
     * Torrents being removed, by info hash. libtorrent removes them in the
     * background, and the same torrent added before that's done gets no peers
     * or data (the old one still holds the connections and deletes the files).
     */
    private val removing = ConcurrentHashMap<String, TorrentHandle>()

    fun remove(handle: TorrentHandle, deleteFiles: Boolean) {
        runCatching {
            if (!handle.isValid) return
            val key = handle.swig().info_hashes().get_best().to_hex()
            // Before removing: an add() right after must already see it
            removing[key] = handle
            if (deleteFiles) manager.remove(handle, SessionHandle.DELETE_FILES) else manager.remove(handle)
        }
    }

    /**
     * Wait (a few seconds at most) until a just-removed copy of [magnet] is gone.
     * Sleeps: never call it on the main thread or while holding a lock the main
     * thread takes (TorrentWarmer calls it before taking its lock).
     */
    fun awaitRemoved(magnet: String) {
        val ec = error_code()
        val params = libtorrent.parse_magnet_uri(magnet, ec)
        if (ec.value() != 0) return
        val key = params.getInfo_hashes().get_best().to_hex()
        val old = removing[key] ?: return
        val deadline = System.currentTimeMillis() + REMOVE_WAIT_MS
        while (runCatching { old.isValid }.getOrDefault(false) && System.currentTimeMillis() < deadline) {
            Thread.sleep(50)
        }
        removing.remove(key, old)
    }

    fun downloadRate(): Long = if (manager.isRunning) manager.downloadRate() else 0

    /**
     * Make libtorrent try the peers [handle] already knows again. It doesn't on
     * its own: its count of peers worth trying stays 0 once the torrent was
     * finished (or rechecked), and it gives up on peers that failed a few
     * times, so a known seed is never retried and announces returning the same
     * peers don't help. Any max_failcount change recounts; resuming retries the
     * given-up ones. Only for torrents nobody else manages (streams).
     */
    fun reconnectKnownPeers(handle: TorrentHandle) {
        runCatching {
            if (!manager.isRunning || !handle.isValid) return
            val name = settings_pack.int_types.max_failcount.swigValue()
            val failCount = manager.settings()?.getInteger(name) ?: return
            manager.applySettings(SettingsPack().setInteger(name, failCount + 1))
            manager.applySettings(SettingsPack().setInteger(name, failCount))
            handle.pause()
            handle.resume()
        }
    }

    companion object {
        private const val REMOVE_WAIT_MS = 5_000L
        private const val DHT_BOOTSTRAP_NODES =
            "dht.libtorrent.org:25401,router.utorrent.com:6881," +
                "dht.transmissionbt.com:6881,router.bittorrent.com:6881"

        /**
         * Name of the file libtorrent keeps the data of unwanted (IGNORE) files in,
         * in the save folder: ".<info hash>.parts". Stream cache trimming must keep
         * it for torrents in use. Null if the handle is no longer valid.
         */
        fun partFileName(handle: TorrentHandle): String? = runCatching {
            ".${handle.swig().info_hashes().get_best().to_hex()}.parts"
        }.getOrNull()

        /** Torrent metadata as a .torrent file, so it can be reused without peers. */
        fun saveMetadata(info: TorrentInfo, file: File) {
            if (file.isFile) return
            runCatching {
                val params = add_torrent_params()
                params.set_ti(info.swig())
                val bytes = Vectors.byte_vector2bytes(libtorrent.write_torrent_file_buf_ex(params))
                file.parentFile?.mkdirs()
                file.writeBytes(bytes)
            }
        }

        fun loadMetadata(file: File): TorrentInfo? {
            if (!file.isFile) return null
            return runCatching { TorrentInfo(file) }.getOrNull()?.takeIf { it.isValid }
                ?: run { file.delete(); null } // corrupt: fetch it from peers again
        }
    }
}
