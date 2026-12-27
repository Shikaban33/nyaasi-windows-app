package com.nyaatorrent.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.nyaatorrent.NyaaApp
import com.nyaatorrent.data.AniList
import com.nyaatorrent.data.AnimeInfo
import com.nyaatorrent.data.AppSettings
import com.nyaatorrent.data.ENGINE_VLC
import com.nyaatorrent.data.HomeSection
import com.nyaatorrent.data.NyaaClient
import com.nyaatorrent.data.SearchResult
import com.nyaatorrent.data.guessTitle
import com.nyaatorrent.data.torrentKey
import com.nyaatorrent.player.DeviceDecoders
import com.nyaatorrent.player.LocalSource
import com.nyaatorrent.player.PlaybackSource
import com.nyaatorrent.player.PlayerController
import com.nyaatorrent.player.TorrentSource
import com.nyaatorrent.torrent.DownloadItem
import com.nyaatorrent.torrent.EpisodeList
import com.nyaatorrent.torrent.GroupingUi
import com.nyaatorrent.torrent.ReleaseFacts
import com.nyaatorrent.torrent.ReleaseWarnings
import com.nyaatorrent.torrent.ResultGroup
import com.nyaatorrent.torrent.StreamCache
import com.nyaatorrent.torrent.StreamSession
import com.nyaatorrent.torrent.StreamingSession
import com.nyaatorrent.torrent.VideoFile
import com.nyaatorrent.torrent.groupResults
import com.nyaatorrent.torrent.initialGroupingUi
import com.nyaatorrent.torrent.revealResult
import com.nyaatorrent.torrent.selectChip
import com.nyaatorrent.torrent.toggleShowHidden
import com.nyaatorrent.torrent.releaseFacts as parseReleaseFacts
import com.nyaatorrent.torrent.releaseWarnings as checkRelease
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap

enum class Page(val label: String) { HOME("Home"), SEARCH("Search"), FAVORITES("Favorites"), DOWNLOADS("Downloads"), SETTINGS("Settings") }

sealed interface HomeState {
    data object Loading : HomeState
    data class Loaded(val sections: List<HomeSection>) : HomeState
    data class Failed(val message: String) : HomeState
}

data class SearchState(
    val query: String = "",
    val loading: Boolean = false,
    val results: List<SearchResult> = emptyList(),
    /** [results] by release group (release-picker), worked out with them off the main thread. */
    val groups: List<ResultGroup> = emptyList(),
    val error: String = "",
    val searched: Boolean = false,
)

sealed interface DetailsState {
    data object Loading : DetailsState
    data class Found(val info: AnimeInfo, val query: String) : DetailsState
    data class NotFound(val query: String) : DetailsState
    data class Failed(val message: String, val query: String) : DetailsState
}

sealed interface EpisodesState {
    data object Loading : EpisodesState
    data class Loaded(val episodes: List<VideoFile>) : EpisodesState
    data class Failed(val message: String) : EpisodesState
}

class AppViewModel(app: Application) : AndroidViewModel(app) {
    private val container = (app as NyaaApp).container
    val settings: StateFlow<AppSettings> = container.settings.state
    val favorites = container.library.favorites
    val history = container.library.history
    val downloads = container.downloads.items
    val downloadedFiles = container.downloads.files
    val downloadDir: File get() = container.downloads.downloadDir

    // Lite mode has no Home page (AniList): start on Search
    val page = MutableStateFlow(if (container.settings.current.liteMode) Page.SEARCH else Page.HOME)

    // ── Home ─────────────────────────────────────────────────────────────────

    private val _home = MutableStateFlow<HomeState>(HomeState.Loading)
    val home: StateFlow<HomeState> = _home.asStateFlow()
    private var homeLoaded = false

    fun loadHome(force: Boolean = false) {
        if (homeLoaded && !force) return
        homeLoaded = true
        _home.value = HomeState.Loading
        viewModelScope.launch {
            _home.value = try {
                HomeState.Loaded(AniList.homeSections())
            } catch (e: IOException) {
                homeLoaded = false
                HomeState.Failed(e.message ?: "Couldn't reach AniList")
            }
        }
    }

    // ── Search ───────────────────────────────────────────────────────────────

    private val _search = MutableStateFlow(SearchState())
    val search: StateFlow<SearchState> = _search.asStateFlow()
    private var searchJob: Job? = null

    /**
     * The grouped results' chip filter, collapsed groups, chosen variants...: here rather than
     * in the screen, whose state is dropped while the player is open. Reset by every search.
     */
    private val _grouping = MutableStateFlow(GroupingUi())
    val grouping: StateFlow<GroupingUi> = _grouping.asStateFlow()

    /**
     * Set when the Search page opens showing an earlier search: the first
     * tap into the box clears it for a new one. Searching and typing on the
     * page keep the text.
     */
    private var clearQueryOnEdit = false

    init {
        viewModelScope.launch {
            var previous = page.value
            page.collect { current ->
                if (current == Page.SEARCH && previous != Page.SEARCH) onSearchPageOpened()
                previous = current
            }
        }
    }

    private fun onSearchPageOpened() {
        val s = _search.value
        if (!s.searched && !s.loading && s.query.isBlank()) {
            // First visit since the app started: show the last search again
            val last = settings.value.lastQuery
            if (last.isNotBlank()) search(last)
        }
        clearQueryOnEdit = _search.value.query.isNotBlank()
    }

    /** The search box got focus: clear an earlier search (once per visit). */
    fun startEditingQuery() {
        if (clearQueryOnEdit) {
            clearQueryOnEdit = false
            setQuery("")
        }
    }

    fun clearSearchHistory() = container.settings.update { it.copy(searchHistory = emptyList()) }

    fun setQuery(query: String) {
        _search.value = _search.value.copy(query = query)
    }

    fun search(query: String = _search.value.query) {
        val s = settings.value
        searchJob?.cancel()
        returnPending = false // a new search: an earlier Watch's card isn't returned to
        _search.value = _search.value.copy(query = query, loading = true, error = "")
        val term = query.trim().replace('\n', ' ')
        if (term.isNotBlank() && (term != s.lastQuery || s.searchHistory.firstOrNull() != term)) {
            container.settings.update {
                it.copy(
                    lastQuery = term,
                    searchHistory = com.nyaatorrent.data.addToSearchHistory(it.searchHistory, term),
                )
            }
        }
        searchJob = viewModelScope.launch {
            _search.value = try {
                val results = NyaaClient.search(query, s.category, s.subcategory, s.filter, s.sort)
                // Parse every name now, off the main thread: the cards then only read the facts.
                // The groups too (each name parsed once more by release-picker)
                val groups = withContext(Dispatchers.Default) {
                    results.forEach { releaseFacts(it) }
                    groupResults(results, s.sort)
                }
                // A new search starts its grouping over: no filter, the top groups open
                _grouping.value = initialGroupingUi(groups, settings.value.hiddenGroups.keys)
                _search.value.copy(loading = false, results = results, groups = groups, searched = true)
            } catch (e: IOException) {
                _search.value.copy(loading = false, error = "Search failed: ${e.message}", searched = true)
            }
        }
    }

    /** From a home page poster: search anime for that show. */
    fun searchFor(term: String) {
        container.settings.update { it.copy(category = "Anime") }
        page.value = Page.SEARCH
        search(term)
    }

    fun updateSettings(change: (AppSettings) -> AppSettings) {
        container.settings.update(change)
    }

    // ── Release groups (the grouped search results) ──────────────────────────

    /** A group chip pressed ([key] null: All); [multi]: phones pick several groups, TVs one. */
    fun selectGroupChip(key: String?, multi: Boolean) = _grouping.update { selectChip(it, key, multi) }

    fun toggleGroupCollapsed(key: String) = _grouping.update {
        it.copy(collapsed = if (key in it.collapsed) it.collapsed - key else it.collapsed + key)
    }

    /** TV: list all of a group's cards, past the first few. */
    fun showAllOfGroup(key: String) = _grouping.update { it.copy(showAll = it.showAll + key) }

    fun selectVariant(cardId: String, resultKey: String) =
        _grouping.update { it.copy(variants = it.variants + (cardId to resultKey)) }

    fun toggleShowHiddenGroups() = _grouping.update { toggleShowHidden(it, settings.value.hiddenGroups.keys) }

    fun toggleAllGroupChips() = _grouping.update { it.copy(allChips = !it.allChips) }

    fun setGroupedResults(on: Boolean) = updateSettings { it.copy(groupResults = on) }

    /** Hide a release group from search results (kept; Settings unhides it). */
    fun hideGroup(key: String, name: String) {
        updateSettings { it.copy(hiddenGroups = it.hiddenGroups + (key to name)) }
        _grouping.update { it.copy(filter = it.filter - key, collapsed = it.collapsed + key) }
    }

    fun unhideGroup(key: String) = updateSettings { it.copy(hiddenGroups = it.hiddenGroups - key) }

    /**
     * Set by a Watch on the grouped Search page: the grouped list shows the watched release again
     * once back (see [takeGroupedReturn]). Other pages and Flat mode don't set it, and a new search
     * clears it, so a later search never jumps to an old Watch.
     */
    private var returnPending = false

    /**
     * Back from the player: the watched result's key, its card made visible and its variant
     * picked (once per Watch). Null when there is none or this search doesn't hold it.
     */
    fun takeGroupedReturn(): String? {
        val groups = _search.value.groups
        if (!returnPending || groups.isEmpty()) return null
        returnPending = false
        val key = lastWatchedKey ?: return null
        _grouping.value = revealResult(groups, settings.value.hiddenGroups.keys, _grouping.value, key) ?: return null
        return key
    }

    // ── Details ──────────────────────────────────────────────────────────────

    private val details = mutableMapOf<String, MutableStateFlow<DetailsState>>()

    /** AniList details for a result card (looked up the first time it opens). */
    fun detailsFor(releaseName: String): StateFlow<DetailsState> {
        details[releaseName]?.let { return it }
        // Store the flow first: lookup() fills the one in the map
        val flow = MutableStateFlow<DetailsState>(DetailsState.Loading)
        details[releaseName] = flow
        lookup(releaseName, guessTitle(releaseName))
        return flow
    }

    fun lookup(releaseName: String, query: String) {
        val flow = details.getOrPut(releaseName) { MutableStateFlow(DetailsState.Loading) }
        flow.value = DetailsState.Loading
        viewModelScope.launch {
            flow.value = try {
                AniList.details(query)?.let { DetailsState.Found(it, query) } ?: DetailsState.NotFound(query)
            } catch (e: IOException) {
                DetailsState.Failed(e.message ?: "Couldn't reach AniList", query)
            }
        }
    }

    // ── Episodes ─────────────────────────────────────────────────────────────

    private val episodeLists = mutableMapOf<String, MutableStateFlow<EpisodesState>>()

    /** A result's episodes (fetched from Nyaa the first time its list opens). */
    fun episodesFor(result: SearchResult): StateFlow<EpisodesState> {
        episodeLists[result.key]?.let { return it }
        val flow = MutableStateFlow<EpisodesState>(EpisodesState.Loading)
        episodeLists[result.key] = flow
        loadEpisodes(result)
        return flow
    }

    fun loadEpisodes(result: SearchResult) {
        val flow = episodeLists.getOrPut(result.key) { MutableStateFlow(EpisodesState.Loading) }
        flow.value = EpisodesState.Loading
        viewModelScope.launch {
            flow.value = try {
                val metaDir = File(container.engine.streamDir, StreamSession.METADATA_DIR)
                EpisodesState.Loaded(EpisodeList.load(result, metaDir))
            } catch (e: IOException) {
                EpisodesState.Failed(e.message ?: "Couldn't reach Nyaa")
            }
        }
    }

    // ── Release facts and warnings (safety, device decoders) ─────────────────

    /** [ReleaseFacts] by name and size: each result's name is parsed once (see [releaseFacts]). */
    private val facts = ConcurrentHashMap<String, ReleaseFacts>()

    /**
     * What [result]'s name and size say (quality chips, safety badges, the parse), worked out
     * once per result. Search results are done off the main thread as they arrive; a card
     * (e.g. a favorite) asking first works it out then. Any thread.
     */
    fun releaseFacts(result: SearchResult): ReleaseFacts {
        // Many searches in one session: start over rather than grow without end
        if (facts.size > MAX_RELEASE_FACTS) facts.clear()
        return facts.getOrPut(result.name + '\u0000' + result.size) { parseReleaseFacts(result.name, result.size) }
    }

    /** Releases whose safety warning the user answered "anyway" to, this session (info hashes). */
    private val safetyAccepted = mutableSetOf<String>()
    /** Releases the user plays anyway though this device can't decode them in hardware, this session. */
    private val decodeAccepted = mutableSetOf<String>()

    init {
        // MediaCodecList takes a moment: read it before the first Watch needs it
        viewModelScope.launch(Dispatchers.Default) { runCatching { DeviceDecoders.warmUp() } }
    }

    /**
     * What to tell the user before watching ([forWatch]) or downloading [result]: its safety
     * warnings and, for Watch, whether this device decodes it in hardware. Empty: no question.
     */
    fun releaseWarnings(result: SearchResult, forWatch: Boolean): ReleaseWarnings = checkRelease(
        facts = releaseFacts(result),
        caps = if (forWatch) DeviceDecoders.caps else null,
        vlc = settings.value.playerEngine == ENGINE_VLC,
        safetyAccepted = result.key in safetyAccepted,
        decodeAccepted = result.key in decodeAccepted,
    )

    /** The user said "anyway" to [warnings]: don't ask again about this release this session. */
    fun acceptWarnings(result: SearchResult, warnings: ReleaseWarnings) {
        if (warnings.safety.isNotEmpty()) safetyAccepted += result.key
        if (warnings.decode != null) decodeAccepted += result.key
    }

    // ── Library ──────────────────────────────────────────────────────────────

    fun toggleFavorite(result: SearchResult) = container.library.toggleFavorite(result)
    fun watchInfo(key: String) = container.library.watchInfo(key)

    // ── Downloads ────────────────────────────────────────────────────────────

    fun download(result: SearchResult) {
        viewModelScope.launch {
            // A warm torrent of it is no use any more (Watch will play the download)
            withContext(Dispatchers.IO) { container.warmer.discard(result.key) }
            container.downloads.add(result.magnet, result.name)
        }
    }

    /** Get [result]'s torrent ready (its details or episodes were opened). */
    fun prewarm(result: SearchResult) {
        val progress = container.library.lastWatched(result.key)
        val hint = progress?.takeUnless { it.isFinished }?.episodePath
        container.warmer.warm(result, hint)
    }

    fun pauseDownload(key: String) = container.downloads.pause(key)
    fun resumeDownload(key: String) = container.downloads.resume(key)
    fun removeDownload(key: String, deleteFiles: Boolean) = container.downloads.remove(key, deleteFiles)
    fun deleteDownloadedFile(file: File) = container.downloads.deleteFile(file)
    fun refreshDownloadedFiles() = container.downloads.refreshFiles()

    // ── Stream cache ─────────────────────────────────────────────────────────

    private val _cacheUsage = MutableStateFlow(0L)
    val cacheUsage: StateFlow<Long> = _cacheUsage.asStateFlow()

    fun refreshCacheUsage() {
        viewModelScope.launch {
            _cacheUsage.value = withContext(Dispatchers.IO) { StreamCache.usage(container.engine.streamDir) }
        }
    }

    fun clearStreamCache() {
        viewModelScope.launch {
            withContext(Dispatchers.IO) {
                StreamCache.prune(container.engine.streamDir, 0, keep = activeCacheEntries())
                // The engine's saved .torrent files of what is no longer cached
                container.trimStreamMetadata(maxBytes = 0)
            }
            refreshCacheUsage()
        }
    }

    fun setCacheSize(gb: Int) {
        updateSettings { it.copy(cacheGb = gb) }
        viewModelScope.launch {
            withContext(Dispatchers.IO) {
                StreamCache.prune(container.engine.streamDir, gb * (1L shl 30), keep = activeCacheEntries())
            }
            refreshCacheUsage()
        }
    }

    private fun activeCacheEntries(): Set<String> {
        val stream = (_player.value?.let { currentSource as? TorrentSource })?.stream
        // The library's "<infohash>.go" folder (or, for libtorrent, the torrent's folder and ".parts" file)
        return stream?.cacheEntries().orEmpty() + container.warmer.cacheEntries()
    }

    // ── Player ───────────────────────────────────────────────────────────────

    private val _player = MutableStateFlow<PlayerController?>(null)
    val player: StateFlow<PlayerController?> = _player.asStateFlow()
    private var currentSource: PlaybackSource? = null
    /** The download being watched while it downloads, if any (see DownloadManager.setWatched). */
    private var watchedDownload: String? = null
    /** The last closed player removing its torrent (see PlayerController.release). */
    private var closing: Job? = null
    /** Torrent whose stream is being set up (between Watch and the player opening). */
    private var startingKey: String? = null
    /** Episode to open once that stream is set up (a later tap on another episode wins). */
    private var startingEpisode: String? = null
    /** The stream being set up, if any: the next one waits for it (see watchMagnet). */
    private var starting: Job? = null
    /**
     * Bumped by every new Watch and by closing the player: a stream that
     * finishes setting up after that is closed instead of opened (the player
     * popping up after you backed out, or the older of two taps winning).
     */
    private var startGeneration = 0

    /** The search result last opened in the player: TV focus returns to it afterwards. */
    var lastWatchedResult: String? = null
        private set

    /** The info hash of [lastWatchedResult]: the grouped list finds its card by it. */
    var lastWatchedKey: String? = null
        private set

    /** Stream a search result (or the running download of it). */
    fun watch(result: SearchResult) {
        lastWatchedResult = result.key + result.name
        lastWatchedKey = result.key
        returnPending = watchFromGroupedSearch()
        watchMagnet(result.magnet, result.name, result = result)
    }

    /** Stream one episode of a batch, picked from the result's episode list. */
    fun watchEpisode(result: SearchResult, episode: VideoFile) {
        lastWatchedResult = result.key + result.name
        lastWatchedKey = result.key
        returnPending = watchFromGroupedSearch()
        watchMagnet(result.magnet, result.name, episode.path, result)
    }

    private fun watchFromGroupedSearch(): Boolean = page.value == Page.SEARCH && settings.value.groupResults

    fun watchDownload(item: DownloadItem) = watchMagnet(item.magnet, item.name)

    private fun watchMagnet(magnet: String, title: String, episodePath: String? = null, result: SearchResult? = null) {
        val current = _player.value
        if (current != null && current.playsTorrent(torrentKey(magnet))) {
            // Already streaming it: switch episodes instead of starting over
            // (re-adding a torrent that's still being removed leaves it without peers)
            current.playEpisode(episodePath)
            return
        }
        val startKey = torrentKey(magnet)
        // A second tap while the first is still starting (fetching the .torrent can
        // take seconds): both streams would share one libtorrent torrent, and the
        // first player, closed when the second opens, would remove it under the second
        if (startKey == startingKey) {
            if (episodePath != null) startingEpisode = episodePath
            return
        }
        closePlayer()
        startingKey = startKey
        startingEpisode = episodePath
        val generation = startGeneration
        val previousClose = closing
        val previousStart = starting
        starting = viewModelScope.launch {
            // The player just closed may still be removing this same torrent: taking
            // it over now would hand the new stream a torrent removed a moment later.
            // Same for a stream abandoned while it was still setting up
            previousStart?.join()
            previousClose?.join()
            var isDownload = false
            val source = runCatching {
                // Not cancellable: a stream set up but dropped half-way would keep
                // its torrent in the engine with nobody to close it
                withContext(Dispatchers.IO + NonCancellable) {
                    val s = settings.value
                    val key = torrentKey(magnet)
                    // Marked watched first: a download finishing right now must not
                    // leave the session between handing out its torrent and the mark
                    container.downloads.setWatched(key, true)
                    val existing = container.downloads.handleFor(key)
                    if (existing == null) container.downloads.setWatched(key, false)
                    // A warm torrent is taken over by the stream (the engine joins the two sessions)
                    container.warmer.take(key)
                    val prebufferBytes = s.bufferMb * (1L shl 20)
                    val stream: StreamingSession = if (existing != null) {
                        // A download: watched through libtorrent, on the download's own torrent
                        StreamSession(
                            engine = container.engine,
                            magnet = magnet,
                            saveDir = container.downloads.downloadDir,
                            prebufferBytes = prebufferBytes,
                            readAheadSeconds = s.readAheadSeconds,
                            existing = existing,
                        )
                    } else {
                        if (s.prewarmTorrents && result != null) {
                            // Start with the file list from Nyaa's .torrent instead of
                            // waiting for peers to send it (a few seconds at most)
                            runCatching {
                                EpisodeList.fetchTorrent(result, File(container.engine.streamDir, StreamSession.METADATA_DIR), quick = true)
                            }
                        }
                        // Everything else streams through the torrent-engine library
                        container.streams.open(magnet, prebufferBytes, s.readAheadSeconds)
                    }
                    isDownload = existing != null
                    TorrentSource(stream, guessTitle(title))
                }
            }.getOrElse {
                if (watchedDownload != startKey) container.downloads.setWatched(startKey, false)
                container.warmer.release(startKey)
                if (generation == startGeneration) startingKey = null
                return@launch
            }
            if (generation != startGeneration) {
                // Closed (or another Watch) while it was setting up: don't open it
                if (watchedDownload != startKey) container.downloads.setWatched(startKey, false)
                val keep = settings.value.cacheGb > 0
                // Cache off: a warm session it took over deletes the data too (see TorrentWarmer.release)
                container.warmer.release(startKey, deleteData = !keep)
                withContext(Dispatchers.IO + NonCancellable) { runCatching { source.close(keepFiles = keep) } }
                return@launch
            }
            startingKey = null
            if (isDownload) watchedDownload = startKey
            openPlayer(source, startingEpisode)
        }
    }

    /** Play a downloaded file or folder. */
    fun watchLocal(file: File) {
        closePlayer()
        openPlayer(LocalSource(file))
    }

    private fun openPlayer(source: PlaybackSource, episodePath: String? = null) {
        // Two Watch taps in a row: the first player (still starting when the
        // second was pressed) must not keep playing unseen
        if (_player.value != null) closeCurrentPlayer()
        currentSource = source
        _player.value = PlayerController(
            getApplication(), source, container.library, container.settings, container.engine.streamDir,
            startEpisodePath = episodePath,
            activeStreamEntries = ::activeCacheEntries,
        )
    }

    fun closePlayer() {
        // A stream still setting up is dropped too (see startGeneration)
        startGeneration++
        startingKey = null
        startingEpisode = null
        closeCurrentPlayer()
    }

    private fun closeCurrentPlayer() {
        // The torrent may be warmed again (once libtorrent removed it). Cache off: the
        // player deletes the data (PlayerController.release), and so does a warm
        // session it took over, else the torrent's last session would keep it
        (currentSource as? TorrentSource)?.let {
            container.warmer.release(it.key, deleteData = settings.value.cacheGb <= 0)
        }
        _player.value?.release()?.let { closing = it }
        _player.value = null
        currentSource = null
        watchedDownload?.let { container.downloads.setWatched(it, false) }
        watchedDownload = null
    }

    override fun onCleared() {
        closePlayer()
        super.onCleared()
    }

    private companion object {
        /** Release facts kept before the cache starts over (a search lists up to 75 results). */
        const val MAX_RELEASE_FACTS = 2_000
    }
}
