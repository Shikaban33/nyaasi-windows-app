package com.nyaatorrent.player

import android.content.Context
import android.content.Intent
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector
import com.nyaatorrent.data.AUDIO_FILE_DEFAULT
import com.nyaatorrent.data.ENGINE_VLC
import com.nyaatorrent.data.Library
import com.nyaatorrent.data.SUBTITLES_FIRST
import com.nyaatorrent.data.SUBTITLES_OFF
import com.nyaatorrent.data.SettingsStore
import com.nyaatorrent.data.TRACK_LANGUAGES
import com.nyaatorrent.data.WatchProgress
import com.nyaatorrent.torrent.BufferStatus
import com.nyaatorrent.torrent.StreamCache
import com.nyaatorrent.torrent.VideoFile
import com.nyaatorrent.ui.screens.VLC_SUBTITLE_OPTIONS
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

enum class PlayerPhase { CONNECTING, BUFFERING, PLAYING, ERROR }

data class PlayerUiState(
    val title: String,
    val phase: PlayerPhase = PlayerPhase.CONNECTING,
    val episodes: List<VideoFile> = emptyList(),
    val current: VideoFile? = null,
    val status: BufferStatus = BufferStatus(),
    val message: String = "",
    val isLocal: Boolean = false,
    /** Playing, but waiting for data. */
    val stalled: Boolean = false,
)

/**
 * Plays episodes from a [PlaybackSource]: waits for the torrent's file list,
 * buffers the start (or the resume point), then hands ExoPlayer a data
 * source that reads from the torrent as it downloads. Saves where you are,
 * applies your audio/subtitle languages and moves on to the next episode.
 */
class PlayerController(
    context: Context,
    private val source: PlaybackSource,
    private val library: Library,
    private val settings: SettingsStore,
    private val streamDir: File,
    startEpisodePath: String? = null,
    activeStreamEntries: () -> Set<String> = { emptySet() },
) {
    private val appContext = context.applicationContext
    /** Cache entries in use by any player (see [release]). */
    private val activeStreams: () -> Set<String> = activeStreamEntries
    // An exception in an episode job (libtorrent throwing on a removed torrent in
    // select(), the local server failing to open a port...) would otherwise crash
    // the app: show it on the error card instead
    private val scope = CoroutineScope(
        SupervisorJob() + Dispatchers.Main +
            CoroutineExceptionHandler { _, e -> if (!released) fail("Playback failed: ${e.message}") },
    )
    private var episodeJob: Job? = null
    private var tracksApplied = false
    /** Whether the track choice above already saw the subtitle tracks (see onTracksChanged). */
    private var textTracksApplied = false
    private var durationSent = false
    /** Written on main (release), read on IO too (sendDuration, the exception handler). */
    @Volatile private var released = false
    /** Episode asked for (see [playEpisode]) before the file list arrived. */
    private var requestedEpisode: String? = null

    /** Set after a decoder breaks mid-playback: retry with software decoders first. */
    @Volatile private var preferSoftwareDecoders = false
    private var softwareRetryUsed = false

    private val codecSelector = MediaCodecSelector { mimeType, secure, tunneling ->
        val decoders = MediaCodecSelector.DEFAULT.getDecoderInfos(mimeType, secure, tunneling)
        if (preferSoftwareDecoders) decoders.sortedBy { it.hardwareAccelerated } else decoders
    }

    /** libVLC (the default: plays nearly everything), or null for Android's own player. */
    val vlc: VlcPlayer? = if (settings.current.playerEngine == ENGINE_VLC) {
        VlcPlayer(appContext, VLC_SUBTITLE_OPTIONS)
    } else {
        null
    }

    private val exo: ExoPlayer? = if (vlc != null) null else ExoPlayer.Builder(
        appContext,
        // If the preferred decoder fails, try the device's other decoders
        DefaultRenderersFactory(appContext)
            .setEnableDecoderFallback(true)
            .setMediaCodecSelector(codecSelector),
    )
        .setLoadControl(
            // Torrent reads can stall for a moment: keep a generous buffer
            DefaultLoadControl.Builder()
                .setBufferDurationsMs(30_000, 120_000, 2_500, 5_000)
                .build(),
        )
        // Headphones unplugged: pause instead of carrying on out loud
        .setHandleAudioBecomingNoisy(true)
        .build()

    val player: Player = vlc ?: exo!!

    private val _state = MutableStateFlow(PlayerUiState(source.title, isLocal = source is LocalSource))
    val state: StateFlow<PlayerUiState> = _state.asStateFlow()

    init {
        player.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_READY && !durationSent && player.duration > 0) {
                    durationSent = true
                    sendDuration(player.duration)
                }
                if (playbackState == Player.STATE_ENDED) onEnded()
            }

            override fun onTracksChanged(tracks: Tracks) {
                // Subtitle tracks can show up after the first (video/audio only)
                // track list, e.g. VLC adding its ES one by one: choose again once
                // they are there, or the subtitle language was never applied
                val hasText = tracks.containsType(C.TRACK_TYPE_TEXT)
                if (!tracks.isEmpty && (!tracksApplied || (hasText && !textTracksApplied))) {
                    tracksApplied = true
                    textTracksApplied = hasText
                    applyTrackPreferences(tracks)
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                if (exo != null && isDecoderError(error) && !softwareRetryUsed) {
                    // Some hardware decoders (and emulators) break on certain files:
                    // try once more with the software decoders, from the same spot
                    softwareRetryUsed = true
                    preferSoftwareDecoders = true
                    exo.prepare()
                    exo.playWhenReady = true
                    return
                }
                _state.update { it.copy(phase = PlayerPhase.ERROR, message = describe(error)) }
            }
        })
        scope.launch { start(startEpisodePath) }
        scope.launch { saveProgressPeriodically() }
    }

    /**
     * Tell the source the playing episode's duration (its read-ahead follows
     * the bitrate). An engine call: off the main thread. The session applies
     * it only while [video] is still its selected file (checked under its own
     * lock, so a switch to the next episode in between can't get this one's
     * duration), and ignores it once closed.
     */
    private fun sendDuration(durationMs: Long) {
        val video = _state.value.current ?: return
        scope.launch {
            withContext(Dispatchers.IO) {
                if (!released) runCatching { source.setDuration(video, durationMs) }
            }
        }
    }

    private suspend fun start(startEpisodePath: String?) {
        withContext(Dispatchers.IO) {
            source.awaitReady { status -> _state.update { it.copy(status = status) } }
        }
        if (released) return
        val episodes = runCatching { withContext(Dispatchers.IO) { source.videoFiles() } }.getOrElse {
            fail("Could not read the torrent: ${it.message}")
            return
        }
        if (episodes.isEmpty()) {
            fail("There are no video files in this torrent.")
            return
        }
        _state.update { it.copy(episodes = episodes) }
        val wanted = requestedEpisode ?: startEpisodePath ?: library.lastWatched(source.key)?.episodePath
        play(episodes.firstOrNull { it.path == wanted } ?: episodes.first())
    }

    /** Torrents only: a downloaded file opens from the Downloads page instead. */
    val canOpenElsewhere: Boolean get() = source is TorrentSource

    /**
     * Hand the episode to another video app (VLC, MX Player...). It streams
     * from this app's local server, so the stream keeps going while this
     * player stays open (paused) behind it.
     */
    fun openInOtherPlayer(context: Context) {
        val video = _state.value.current ?: return
        if (source !is TorrentSource || released) return
        scope.launch {
            val uri = runCatching { withContext(Dispatchers.IO) { source.streamUri(video) } }.getOrNull() ?: return@launch
            player.pause()
            val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, "video/*")
            val chooser = Intent.createChooser(view, "Open with").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { context.startActivity(chooser) }
        }
    }

    /**
     * The app is out of sight (set by PlayerScreen on stop/start): pause, and an
     * episode that finishes buffering meanwhile waits instead of playing unseen.
     */
    var inBackground = false
        set(value) {
            field = value
            if (value && !released) player.pause()
            // Back on screen: VLC lost its video surface meanwhile (sound only otherwise)
            if (!value && !released) vlc?.reattachViewIfLost()
        }

    /** Whether this player is streaming the torrent with this [key]. */
    fun playsTorrent(key: String): Boolean = !released && source is TorrentSource && source.key == key

    /** Switch to the episode at [path] (null: keep playing what's playing). */
    fun playEpisode(path: String?) {
        if (path == null || released) return
        val s = _state.value
        val episode = s.episodes.firstOrNull { it.path == path }
        if (episode == null) {
            requestedEpisode = path // file list not here yet: start with it
        } else if (episode != s.current) {
            play(episode)
        }
    }

    /** Start (or switch to) an episode, resuming where you left it. */
    fun play(video: VideoFile) {
        // The Next button or an ended episode after closing: the player is gone
        if (released) return
        saveProgress()
        episodeJob?.cancel()
        player.stop()
        player.clearMediaItems()
        tracksApplied = false
        textTracksApplied = false
        durationSent = false
        // Hardware decoding again for each episode: one broken file shouldn't
        // leave the rest of the batch on the (slower, 8-bit only) software decoders
        preferSoftwareDecoders = false
        softwareRetryUsed = false
        val saved = library.progressFor(source.key, video.path)?.takeUnless { it.isFinished }
        val resumeMs = saved?.positionMs ?: 0L
        val fraction = if (saved != null && saved.durationMs > 0) resumeMs.toFloat() / saved.durationMs else 0f
        _state.update { it.copy(current = video, phase = PlayerPhase.BUFFERING, message = "", stalled = false) }
        episodeJob = scope.launch {
            withContext(Dispatchers.IO) { source.select(video, fraction) }
            // Download the beginning (and the resume point) before playing.
            // bufferStatus() runs the stall watchdog too (status.problem)
            while (isActive) {
                val status = withContext(Dispatchers.IO) { source.bufferStatus() }
                _state.update { it.copy(status = status) }
                if (status.ready) break
                delay(300)
            }
            if (exo != null) {
                exo.setMediaSource(source.mediaSource(appContext, video))
                exo.prepare()
                if (resumeMs > 0) exo.seekTo(resumeMs)
            } else {
                val uri = withContext(Dispatchers.IO) { source.streamUri(video) }
                player.setMediaItem(MediaItem.fromUri(uri), resumeMs)
                player.prepare()
            }
            // Buffering may finish after the app went to the background: don't start then
            player.playWhenReady = !inBackground
            _state.update { it.copy(phase = PlayerPhase.PLAYING) }
            // Keep the download stats fresh while playing. The stall watchdog runs
            // every tick (it rate-limits itself); the stats, which cost several
            // libtorrent calls, every other tick and not while out of sight
            var tick = 0
            while (isActive) {
                delay(STATUS_POLL_MS)
                val full = tick++ % 2 == 0 && !inBackground
                // For the stall watchdog: VLC reads through the library's own server,
                // so only the player can tell that it waits for data
                val waiting = player.playbackState == Player.STATE_BUFFERING && player.playWhenReady
                (source as? TorrentSource)?.stream?.setPlayerWaiting(waiting)
                val (status, problem) = withContext(Dispatchers.IO) {
                    (if (full) source.bufferStatus() else null) to streamHealth()
                }
                _state.update {
                    it.copy(
                        status = (status ?: it.status).copy(problem = problem),
                        stalled = player.playbackState == Player.STATE_BUFFERING,
                    )
                }
                if (!full) continue
                // Near the end, start downloading the next episode
                val next = nextEpisode()
                val duration = player.duration
                if (next != null && duration > 0 && duration - player.currentPosition <= PRELOAD_BEFORE_END_MS) {
                    withContext(Dispatchers.IO) { source.prefetch(next) }
                }
            }
        }
    }

    /**
     * The stream's stall watchdog (StreamingSession.checkHealth, which
     * rate-limits itself): what's wrong, "" when fine. Off the main thread (it
     * asks the engine). Never fails: the status loop must go on.
     */
    private fun streamHealth(): String {
        val stream = (source as? TorrentSource)?.stream ?: return ""
        if (stream.closed) return ""
        return runCatching { stream.checkHealth() }.getOrDefault("")
    }

    fun nextEpisode(): VideoFile? {
        val s = _state.value
        val index = s.episodes.indexOf(s.current)
        return s.episodes.getOrNull(index + 1)
    }

    private fun onEnded() {
        saveProgress(finished = true)
        if (settings.current.autoPlayNext) nextEpisode()?.let { play(it) }
    }

    private fun isDecoderError(error: PlaybackException) = error.errorCode in DECODER_ERRORS

    private fun describe(error: PlaybackException): String = when {
        isDecoderError(error) ->
            "This device can't play this video's format (often 10-bit HEVC/x265). " +
                "Try another release of the episode, e.g. one marked AVC, x264 or H.264."
        error.errorCode == PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED ||
            error.errorCode == PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED ->
            "This file's format isn't supported. Try another release of the episode."
        vlc != null && error.message != null -> error.message!!
        else -> "Playback failed: ${error.errorCodeName}"
    }

    private fun fail(message: String) {
        _state.update { it.copy(phase = PlayerPhase.ERROR, message = message) }
    }

    // ── Watch history ────────────────────────────────────────────────────────

    private suspend fun saveProgressPeriodically() {
        while (scope.isActive) {
            delay(5000)
            if (player.isPlaying) saveProgress()
        }
    }

    private fun saveProgress(finished: Boolean = false) {
        val video = _state.value.current ?: return
        val duration = player.duration.takeIf { it > 0 } ?: return
        val position = if (finished) duration else player.currentPosition
        if (position < 5_000 && !finished) return // barely started: keep the old spot
        library.saveProgress(
            WatchProgress(
                key = source.key,
                title = source.title,
                episodeName = video.name,
                episodePath = video.path,
                positionMs = position,
                durationMs = duration,
            ),
        )
    }

    // ── Audio and subtitle languages ─────────────────────────────────────────

    private fun applyTrackPreferences(tracks: Tracks) {
        val s = settings.current
        val builder = player.trackSelectionParameters.buildUpon()
        if (s.audioLanguage != AUDIO_FILE_DEFAULT) {
            findTrack(tracks, C.TRACK_TYPE_AUDIO, s.audioLanguage)?.let { builder.setOverrideForType(it) }
        }
        when (s.subtitleLanguage) {
            SUBTITLES_OFF -> builder.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
            SUBTITLES_FIRST -> {
                builder.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false).setIgnoredTextSelectionFlags(0)
                findTrack(tracks, C.TRACK_TYPE_TEXT, null)?.let { builder.setOverrideForType(it) }
            }
            else -> {
                builder.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false)
                    // Fallback when no override applies: ExoPlayer's own selector
                    // only picks subtitles flagged default, forced or in a preferred
                    // language. The subtitle menu's "None" also leaves every flag
                    // ignored for later episodes
                    .setIgnoredTextSelectionFlags(0)
                    .setPreferredTextLanguages(*TRACK_LANGUAGES[s.subtitleLanguage].orEmpty().toTypedArray())
                (findTrack(tracks, C.TRACK_TYPE_TEXT, s.subtitleLanguage)
                    ?: findTrack(tracks, C.TRACK_TYPE_TEXT, null))
                    ?.let { builder.setOverrideForType(it) }
            }
        }
        player.trackSelectionParameters = builder.build()
    }

    /** The first supported track of [type] in [language] (any language when null). */
    /**
     * The first track of [type] in [language] (any language when null). For
     * subtitles, full ones win over "Signs & Songs"/forced tracks, as on Windows.
     */
    private fun findTrack(tracks: Tracks, type: Int, language: String?): TrackSelectionOverride? {
        var partial: TrackSelectionOverride? = null
        for (group in tracks.groups) {
            if (group.type != type) continue
            for (i in 0 until group.length) {
                if (!group.isTrackSupported(i)) continue
                val format = group.getTrackFormat(i)
                if (!trackMatchesLanguage(format.language, format.label, language)) continue
                val override = TrackSelectionOverride(group.mediaTrackGroup, i)
                val isPartial = type == C.TRACK_TYPE_TEXT &&
                    isPartialSubtitle(format.label, format.selectionFlags and C.SELECTION_FLAG_FORCED != 0)
                if (!isPartial) return override
                if (partial == null) partial = override
            }
        }
        return partial
    }

    // ── Closing ──────────────────────────────────────────────────────────────

    /**
     * Stop playing; torrent data is kept for the stream cache when it is on.
     * Returns the job closing the torrent: a new stream of the same torrent
     * waits for it (see AppViewModel.watchMagnet), so a download being watched
     * is never handed over half-closed.
     */
    fun release(): Job? {
        if (released) return null
        released = true
        saveProgress()
        episodeJob?.cancel()
        player.release()
        val limit = settings.current.cacheGb * (1L shl 30)
        val keep = limit > 0
        val stream = (source as? TorrentSource)?.stream
        // A stored name (no engine call): fine on the main thread
        val entry = stream?.cacheEntry()
        val inStreamCache = stream?.inStreamCache == true
        scope.cancel()
        // No exception handler on these: anything thrown would end the app, so catch it
        val closing = CoroutineScope(Dispatchers.IO).launch {
            runCatching { source.close(keepFiles = keep) }
        }
        if (inStreamCache) {
            CoroutineScope(Dispatchers.IO).launch {
                closing.join()
                runCatching {
                    if (keep && entry != null) StreamCache.markUsed(streamDir, entry)
                    delay(1000) // let the engine finish closing the torrent
                    // Never the stream a newly opened player is using
                    StreamCache.prune(streamDir, limit, keep = activeStreams())
                }
            }
        }
        return closing
    }
}

/** Start downloading the next episode when this much of the current one is left. */
private const val PRELOAD_BEFORE_END_MS = 5 * 60_000L // start downloading the next episode then

/** How often the playing episode's status (and the stall watchdog) is polled. */
private const val STATUS_POLL_MS = 500L

/** Subtitle tracks that only cover signs/songs (full subtitles are preferred). */
private val PARTIAL_SUBS = Regex("sign|song|forced", RegexOption.IGNORE_CASE)

/**
 * Whether a track ([trackLanguage]: its ISO code, [trackLabel]: its title) is
 * in [language], a [TRACK_LANGUAGES] name; any track matches a null language.
 * Matches "jpn", "ja", "ja-JP", or a label naming the language. Unit-tested.
 */
internal fun trackMatchesLanguage(trackLanguage: String?, trackLabel: String?, language: String?): Boolean {
    if (language == null) return true
    val codes = TRACK_LANGUAGES[language].orEmpty()
    val lang = trackLanguage?.lowercase().orEmpty()
    val label = trackLabel?.lowercase().orEmpty()
    return codes.any { lang == it || lang.startsWith("$it-") } || label.contains(language.lowercase())
}

/** A "Signs & Songs" or forced subtitle track: full subtitles are preferred over it. Unit-tested. */
internal fun isPartialSubtitle(trackLabel: String?, forced: Boolean): Boolean =
    PARTIAL_SUBS.containsMatchIn(trackLabel.orEmpty()) || forced

private val DECODER_ERRORS = setOf(
    PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
    PlaybackException.ERROR_CODE_DECODER_QUERY_FAILED,
    PlaybackException.ERROR_CODE_DECODING_FAILED,
    PlaybackException.ERROR_CODE_DECODING_FORMAT_EXCEEDS_CAPABILITIES,
    PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED,
)
