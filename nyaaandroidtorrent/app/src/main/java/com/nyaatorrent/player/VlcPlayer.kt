package com.nyaatorrent.player

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.SimpleBasePlayer
import androidx.media3.common.SimpleBasePlayer.MediaItemData
import androidx.media3.common.SimpleBasePlayer.PositionSupplier
import androidx.media3.common.SimpleBasePlayer.State
import androidx.media3.common.TrackGroup
import androidx.media3.common.TrackSelectionParameters
import androidx.media3.common.Tracks
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import org.videolan.libvlc.LibVLC
import org.videolan.libvlc.Media
import org.videolan.libvlc.MediaPlayer
import org.videolan.libvlc.interfaces.IMedia
import org.videolan.libvlc.util.VLCVideoLayout
import kotlin.math.abs

/**
 * libVLC behind Media3's [Player] interface, so the app's player screen
 * (Media3's controls, track menus, TV remote handling) works unchanged.
 *
 * VLC plays nearly everything Android's own decoders can't: 10-bit H.264,
 * TrueHD/DTS audio, and it draws ASS subtitles with their full styling.
 * The video goes to a [VLCVideoLayout] (see [attachView]); one item at a time.
 */
class VlcPlayer(context: Context, options: List<String>) : SimpleBasePlayer(Looper.getMainLooper()) {
    private val libVlc = LibVLC(context.applicationContext, BASE_OPTIONS + options)
    private val vlc = MediaPlayer(libVlc)

    private var mediaItem: MediaItem? = null
    private var itemUid = 0
    private var prepared = false
    private var playingSeen = false
    private var playWhenReady = false
    private var playbackState = Player.STATE_IDLE
    private var error: PlaybackException? = null
    private var durationMs = C.TIME_UNSET
    private var seekable = false
    private var rate = 1f
    private var tracks = Tracks.EMPTY
    private var trackParams: TrackSelectionParameters = TrackSelectionParameters.getDefaults(context)
    private var lastPositionMs = 0L
    /** Where playback starts or a seek goes: reported until VLC gets there. */
    private var targetMs = -1L
    private var targetSetAt = 0L
    private var viewAttached = false
    private var layout: VLCVideoLayout? = null
    private var released = false
    private val mainHandler = Handler(Looper.getMainLooper())

    init {
        vlc.setEventListener { event -> onVlcEvent(event) }
    }

    // ── Video output ─────────────────────────────────────────────────────────

    fun attachView(layout: VLCVideoLayout) {
        if (released) return
        if (viewAttached) vlc.detachViews()
        vlc.attachViews(layout, null, /* subtitles = */ true, /* textureView = */ false)
        this.layout = layout
        viewAttached = true
    }

    fun detachView() {
        if (viewAttached && !released) vlc.detachViews()
        viewAttached = false
        layout = null
    }

    /**
     * The app is back on screen. Its video surface was destroyed while it was
     * away, and libVLC then detaches from it and turns the video track off
     * (only the sound came back). Attach again, as VLC's own app does.
     */
    fun reattachViewIfLost() {
        val layout = layout ?: return
        if (released || !viewAttached) return
        if (runCatching { vlc.vlcVout.areViewsAttached() }.getOrDefault(true)) return
        runCatching { attachView(layout) }
    }

    // ── VLC events (delivered on the main thread) ────────────────────────────

    private fun onVlcEvent(event: MediaPlayer.Event) {
        // libVLC posts its events to the main looper (VLCObject's default handler).
        // SimpleBasePlayer throws when touched from any other thread, and on the
        // main thread that exception ends the app: never rely on it silently
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { onVlcEvent(event) }
            return
        }
        if (released) return
        when (event.type) {
            MediaPlayer.Event.Opening -> if (prepared) playbackState = Player.STATE_BUFFERING
            MediaPlayer.Event.Buffering -> if (prepared && playbackState != Player.STATE_ENDED) {
                playbackState = if (event.buffering >= 100f) Player.STATE_READY else Player.STATE_BUFFERING
            }
            MediaPlayer.Event.Playing -> {
                if (!prepared) return // late event from a media already stopped
                playingSeen = true
                readMediaInfo()
                refreshTracks()
                playbackState = Player.STATE_READY
            }
            MediaPlayer.Event.Paused -> if (playbackState != Player.STATE_ENDED) playbackState = Player.STATE_READY
            MediaPlayer.Event.LengthChanged -> durationMs = event.lengthChanged.takeIf { it > 0 } ?: durationMs
            MediaPlayer.Event.SeekableChanged -> seekable = event.seekable
            MediaPlayer.Event.TimeChanged -> {
                val time = event.timeChanged
                lastPositionMs = time
                if (targetMs >= 0 && abs(time - targetMs) < TARGET_TOLERANCE_MS) targetMs = -1
                if (playbackState == Player.STATE_BUFFERING && vlc.isPlaying) playbackState = Player.STATE_READY
            }
            MediaPlayer.Event.ESAdded, MediaPlayer.Event.ESDeleted, MediaPlayer.Event.ESSelected ->
                if (playingSeen) refreshTracks()
            MediaPlayer.Event.EndReached -> {
                lastPositionMs = durationMs.takeIf { it > 0 } ?: lastPositionMs
                playbackState = Player.STATE_ENDED
            }
            MediaPlayer.Event.EncounteredError -> {
                error = PlaybackException(
                    "VLC couldn't play this file. Try another release of the episode.",
                    null,
                    PlaybackException.ERROR_CODE_UNSPECIFIED,
                )
                targetMs = lastPositionMs // "play" again retries from here
                prepared = false
                playbackState = Player.STATE_IDLE
            }
            else -> return
        }
        invalidateState()
    }

    private fun readMediaInfo() {
        vlc.length.takeIf { it > 0 }?.let { durationMs = it }
        seekable = vlc.isSeekable
    }

    /** VLC's audio and subtitle tracks as Media3 tracks (for the menus and language picks). */
    private fun refreshTracks() {
        val info = HashMap<Int, IMedia.Track>()
        vlc.media?.let { media ->
            for (i in 0 until media.trackCount) media.getTrack(i)?.let { info[it.id] = it }
            media.release() // getMedia() hands out a reference
        }
        val groups = ArrayList<Tracks.Group>()
        val spuIds = vlc.spuTracks.orEmpty().map { it.id }.filter { it >= 0 }
        syncSubtitleTrack(spuIds)
        val audio = vlc.audioTrack
        val spu = vlc.spuTrack
        if (vlc.videoTracksCount > 0) {
            val format = Format.Builder().setId("v").setSampleMimeType(MimeTypes.VIDEO_UNKNOWN).build()
            groups += Tracks.Group(TrackGroup("v", format), false, intArrayOf(C.FORMAT_HANDLED), booleanArrayOf(true))
        }
        vlc.audioTracks.orEmpty().filter { it.id >= 0 }.forEach {
            groups += group(AUDIO_PREFIX, it.id, it.name, info[it.id], MimeTypes.AUDIO_UNKNOWN, it.id == audio)
        }
        vlc.spuTracks.orEmpty().filter { it.id >= 0 }.forEach {
            groups += group(TEXT_PREFIX, it.id, it.name, info[it.id], MimeTypes.TEXT_UNKNOWN, it.id == spu)
        }
        tracks = Tracks(groups)
    }

    /**
     * Show the subtitle track Media3's selection asks for. The choice can come
     * before VLC lists that track (subtitle streams can appear after playback
     * started), and VLC itself only turns on subtitles flagged default: without
     * this, VLC kept showing no subtitles.
     */
    private fun syncSubtitleTrack(spuIds: List<Int>) {
        if (C.TRACK_TYPE_TEXT in trackParams.disabledTrackTypes) return
        val wanted = trackParams.overrides.keys
            .firstOrNull { it.id.startsWith(TEXT_PREFIX) }
            ?.id?.removePrefix(TEXT_PREFIX)?.toIntOrNull() ?: return
        if (wanted in spuIds && vlc.spuTrack != wanted) vlc.setSpuTrack(wanted)
    }

    private fun group(prefix: String, id: Int, name: String?, track: IMedia.Track?, mime: String, selected: Boolean): Tracks.Group {
        val key = "$prefix$id"
        val format = Format.Builder()
            .setId(key)
            .setSampleMimeType(mime)
            .setLanguage(track?.language)
            .setLabel(name ?: track?.description)
            .build()
        return Tracks.Group(TrackGroup(key, format), false, intArrayOf(C.FORMAT_HANDLED), booleanArrayOf(selected))
    }

    // ── Player state ─────────────────────────────────────────────────────────

    override fun getState(): State {
        val builder = State.Builder()
            .setAvailableCommands(COMMANDS)
            .setPlayWhenReady(playWhenReady, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
            .setSeekBackIncrementMs(SEEK_INCREMENT_MS)
            .setSeekForwardIncrementMs(SEEK_INCREMENT_MS)
            .setTrackSelectionParameters(trackParams)
            .setPlaybackParameters(PlaybackParameters(rate))
        val item = mediaItem ?: return builder.setPlaybackState(Player.STATE_IDLE).build()
        val data = MediaItemData.Builder(itemUid)
            .setMediaItem(item)
            .setDurationUs(if (durationMs > 0) durationMs * 1000 else C.TIME_UNSET)
            .setIsSeekable(seekable)
            .setTracks(tracks)
            .build()
        return builder
            .setPlaylist(listOf(data))
            .setCurrentMediaItemIndex(0)
            .setPlaybackState(if (error != null) Player.STATE_IDLE else playbackState)
            .setPlayerError(error)
            // Media3 rejects (throws on) "loading" together with an error / STATE_IDLE
            .setIsLoading(error == null && playbackState == Player.STATE_BUFFERING)
            .setContentPositionMs(PositionSupplier { positionMs() })
            .build()
    }

    private fun positionMs(): Long {
        if (targetMs >= 0) {
            if (SystemClock.elapsedRealtime() - targetSetAt < TARGET_TIMEOUT_MS || !prepared) return targetMs
            targetMs = -1 // VLC never reported reaching it: trust VLC
        }
        if (playbackState == Player.STATE_ENDED) return lastPositionMs
        val time = if (prepared) vlc.time else -1
        return if (time >= 0) time else lastPositionMs
    }

    private fun setTarget(positionMs: Long) {
        targetMs = positionMs
        targetSetAt = SystemClock.elapsedRealtime()
        lastPositionMs = positionMs
    }

    // ── Commands ─────────────────────────────────────────────────────────────

    override fun handleSetMediaItems(mediaItems: MutableList<MediaItem>, startIndex: Int, startPositionMs: Long): ListenableFuture<*> {
        stopVlc()
        mediaItem = mediaItems.getOrNull(maxOf(0, startIndex))
        itemUid++
        error = null
        durationMs = C.TIME_UNSET
        seekable = false
        tracks = Tracks.EMPTY
        setTarget(if (startPositionMs == C.TIME_UNSET) 0 else startPositionMs)
        playbackState = Player.STATE_IDLE
        return DONE
    }

    override fun handleRemoveMediaItems(fromIndex: Int, toIndex: Int): ListenableFuture<*> {
        stopVlc()
        mediaItem = null
        tracks = Tracks.EMPTY
        playbackState = Player.STATE_IDLE
        return DONE
    }

    override fun handlePrepare(): ListenableFuture<*> {
        val uri = mediaItem?.localConfiguration?.uri ?: return DONE
        error = null
        playingSeen = false
        val media = Media(libVlc, uri)
        val start = maxOf(0L, targetMs)
        if (start > 0) media.addOption(":start-time=${start / 1000.0}")
        media.addOption(":network-caching=$NETWORK_CACHE_MS")
        media.addOption(":file-caching=$FILE_CACHE_MS")
        vlc.media = media
        media.release() // the player keeps its own reference
        prepared = true
        playbackState = Player.STATE_BUFFERING
        if (playWhenReady) vlc.play()
        return DONE
    }

    override fun handleSetPlayWhenReady(playWhenReady: Boolean): ListenableFuture<*> {
        this.playWhenReady = playWhenReady
        if (prepared && playbackState != Player.STATE_ENDED) {
            if (playWhenReady) vlc.play() else vlc.pause()
        }
        return DONE
    }

    override fun handleSeek(mediaItemIndex: Int, positionMs: Long, seekCommand: Int): ListenableFuture<*> {
        val position = if (positionMs == C.TIME_UNSET) 0 else maxOf(0L, positionMs)
        setTarget(position)
        when {
            !prepared -> {} // starts there when prepared
            playbackState == Player.STATE_ENDED -> {
                // Play again after the end: start over from the new spot
                stopVlc()
                setTarget(position)
                handlePrepare()
            }
            else -> vlc.setTime(position)
        }
        return DONE
    }

    override fun handleStop(): ListenableFuture<*> {
        val position = positionMs()
        stopVlc()
        setTarget(position)
        error = null
        playbackState = Player.STATE_IDLE
        return DONE
    }

    override fun handleSetPlaybackParameters(playbackParameters: PlaybackParameters): ListenableFuture<*> {
        rate = playbackParameters.speed
        vlc.rate = rate
        return DONE
    }

    override fun handleSetTrackSelectionParameters(trackSelectionParameters: TrackSelectionParameters): ListenableFuture<*> {
        trackParams = trackSelectionParameters
        var textChosen = false
        for (group in trackSelectionParameters.overrides.keys) {
            val id = group.id
            when {
                id.startsWith(AUDIO_PREFIX) -> id.removePrefix(AUDIO_PREFIX).toIntOrNull()?.let { vlc.setAudioTrack(it) }
                id.startsWith(TEXT_PREFIX) -> id.removePrefix(TEXT_PREFIX).toIntOrNull()?.let {
                    vlc.setSpuTrack(it)
                    textChosen = true
                }
            }
        }
        // Media3's "Off" either disables the type or ignores default subtitles
        val textOff = C.TRACK_TYPE_TEXT in trackSelectionParameters.disabledTrackTypes ||
            (!textChosen && trackSelectionParameters.ignoredTextSelectionFlags and C.SELECTION_FLAG_DEFAULT != 0)
        if (textOff) vlc.setSpuTrack(-1)
        if (playingSeen) refreshTracks()
        return DONE
    }

    override fun handleRelease(): ListenableFuture<*> {
        if (!released) {
            vlc.setEventListener(null)
            mainHandler.removeCallbacksAndMessages(null)
            // Each step on its own: if one throws, the rest must still run. A libVLC
            // object never released throws an AssertionError when the garbage
            // collector finalizes it, which crashes the app at some random later time
            runCatching { stopVlc() }
            runCatching { detachView() }
            released = true
            runCatching { vlc.release() }
            runCatching { libVlc.release() }
        }
        return DONE
    }

    private fun stopVlc() {
        if (prepared) vlc.stop()
        prepared = false
        playingSeen = false
    }

    private companion object {
        val DONE: ListenableFuture<*> = Futures.immediateVoidFuture()
        const val AUDIO_PREFIX = "vlc-a:"
        const val TEXT_PREFIX = "vlc-s:"
        const val SEEK_INCREMENT_MS = 10_000L
        // Torrent data can arrive in bursts: keep a few seconds in hand
        const val NETWORK_CACHE_MS = 5_000
        const val FILE_CACHE_MS = 1_500
        const val TARGET_TOLERANCE_MS = 3_000L
        const val TARGET_TIMEOUT_MS = 4_000L

        val BASE_OPTIONS = listOf(
            "--android-display-chroma=RV32", // 32-bit RGB: the RV16 default dithers software-decoded video
            "--http-reconnect",
            "--audio-time-stretch",
            "--no-sub-autodetect-file", // only what's in the video file
        )

        val COMMANDS: Player.Commands = Player.Commands.Builder().addAll(
            Player.COMMAND_PLAY_PAUSE,
            Player.COMMAND_PREPARE,
            Player.COMMAND_STOP,
            Player.COMMAND_SEEK_TO_DEFAULT_POSITION,
            Player.COMMAND_SEEK_IN_CURRENT_MEDIA_ITEM,
            Player.COMMAND_SEEK_BACK,
            Player.COMMAND_SEEK_FORWARD,
            Player.COMMAND_SET_SPEED_AND_PITCH,
            Player.COMMAND_GET_CURRENT_MEDIA_ITEM,
            Player.COMMAND_GET_TIMELINE,
            Player.COMMAND_SET_MEDIA_ITEM,
            Player.COMMAND_CHANGE_MEDIA_ITEMS,
            Player.COMMAND_GET_TRACKS,
            Player.COMMAND_SET_TRACK_SELECTION_PARAMETERS,
            Player.COMMAND_RELEASE,
        ).build()
    }
}
