package com.nyaatorrent.ui.screens

import android.app.Activity
import android.content.pm.ActivityInfo
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.view.WindowCompat
import androidx.core.view.doOnAttach
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.media3.ui.PlayerView
import com.nyaatorrent.MainActivity
import com.nyaatorrent.R
import com.nyaatorrent.data.AppSettings
import com.nyaatorrent.data.episodeLabel
import com.nyaatorrent.data.formatBytes
import com.nyaatorrent.player.PlayerController
import com.nyaatorrent.player.PlayerPhase
import com.nyaatorrent.ui.components.ButtonKind
import com.nyaatorrent.ui.components.CircleIconButton
import com.nyaatorrent.ui.components.MoonProgress
import com.nyaatorrent.ui.components.OptionPicker
import com.nyaatorrent.ui.components.PillButton
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette
import com.nyaatorrent.ui.theme.Night
import org.videolan.libvlc.util.VLCVideoLayout

/**
 * Full-screen player: Media3's own controls (seek bar, subtitles and audio
 * tracks, D-pad friendly on TVs) with an episode bar on top that shows and
 * hides together with them.
 */
@Composable
fun PlayerScreen(controller: PlayerController, settings: AppSettings, onClose: () -> Unit) {
    val p = LocalPalette.current
    val state by controller.state.collectAsStateWithLifecycle()
    val isTv = LocalIsTv.current
    var controlsVisible by remember { mutableStateOf(true) }
    var playerView by remember { mutableStateOf<PlayerView?>(null) }
    val topBarFocus = remember { FocusRequester() }
    val closeFocus = remember { FocusRequester() }
    val playing = state.phase == PlayerPhase.PLAYING
    // TV remotes: while the video plays, the D-pad drives its controls
    val activity = LocalContext.current as? MainActivity
    DisposableEffect(activity, playerView, playing) {
        val view = playerView
        if (activity != null && view != null && playing) {
            activity.keyInterceptor = { event ->
                handlePlayerRemoteKey(event, view, controller.player) {
                    runCatching { topBarFocus.requestFocus() }.isSuccess
                }
            }
        }
        onDispose { activity?.keyInterceptor = null }
    }
    // Playback (re)starts: hide the controls and the episode bar with them.
    // While loading the controls are switched off, and the player doesn't
    // report hiding them then, so the bar's "visible" flag would get stuck
    LaunchedEffect(playing, playerView) {
        if (playing) {
            playerView?.hideController()
            controlsVisible = false
        }
    }
    // An error card: put the remote on its Close button
    LaunchedEffect(state.phase) {
        if (state.phase == PlayerPhase.ERROR) {
            withFrameNanos { }
            runCatching { closeFocus.requestFocus() }
        }
    }
    BackHandler(onBack = onClose)
    // The app left the screen (Home button, another app, screen off): pause. The
    // player screen stays composed in the background, so without this the
    // episode kept playing (and its sound with it) with nothing on screen
    LifecycleEventEffect(Lifecycle.Event.ON_STOP) { controller.inBackground = true }
    LifecycleEventEffect(Lifecycle.Event.ON_START) { controller.inBackground = false }
    FullscreenEffect(landscape = !isTv)

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        AndroidView(
            factory = { context ->
                val vlc = controller.vlc
                val view = if (vlc == null) {
                    PlayerView(context)
                } else {
                    // Media3's controls over VLC's own video (and subtitle) surfaces
                    (LayoutInflater.from(context).inflate(R.layout.vlc_player_view, null) as PlayerView).also {
                        val layout = VLCVideoLayout(context)
                        it.overlayFrameLayout?.addView(
                            layout,
                            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT),
                        )
                        // VLC sets up its surfaces once the layout is on screen
                        layout.doOnAttach { vlc.attachView(layout) }
                    }
                }
                view.apply {
                    player = controller.player
                    keepScreenOn = true
                    setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING)
                    setShowSubtitleButton(true)
                    setShowNextButton(false)
                    setShowPreviousButton(false)
                    setControllerVisibilityListener(
                        PlayerView.ControllerVisibilityListener { visibility ->
                            controlsVisible = visibility == View.VISIBLE
                        },
                    )
                    isFocusable = true
                    playerView = this
                }
            },
            update = { view ->
                view.subtitleView?.applySubtitleStyle()
                // Until the video plays (and after an error) the remote belongs to
                // the buttons on screen: the hidden player controls would trap it
                view.useController = playing
                view.isFocusable = playing
                view.descendantFocusability =
                    if (playing) android.view.ViewGroup.FOCUS_AFTER_DESCENDANTS
                    else android.view.ViewGroup.FOCUS_BLOCK_DESCENDANTS
            },
            onRelease = {
                it.player = null
                controller.vlc?.detachView()
            },
            modifier = Modifier.fillMaxSize(),
        )

        // Episode bar
        AnimatedVisibility(
            visible = controlsVisible || state.phase != PlayerPhase.PLAYING,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.align(Alignment.TopCenter),
        ) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .background(androidx.compose.ui.graphics.Brush.verticalGradient(listOf(Color.Black.copy(alpha = 0.75f), Color.Transparent)))
                    .safeDrawingPadding()
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                CircleIconButton(Icons.AutoMirrored.Filled.ArrowBack, "Stop", onClose, Modifier.focusRequester(topBarFocus))
                Column(Modifier.weight(1f)) {
                    Text(state.title, color = Color.White, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    val s = state.status
                    val line = when {
                        state.isLocal -> "Playing from your downloads"
                        state.phase == PlayerPhase.PLAYING ->
                            "${formatBytes(s.speedBytes)}/s · ${s.peers} peers · %.0f%% downloaded".format(s.downloadedPercent)
                        else -> null
                    }
                    if (line != null) Text(line, color = Color.White.copy(alpha = 0.7f), fontSize = 12.sp, maxLines = 1)
                }
                if (controller.canOpenElsewhere && state.current != null) {
                    val context = LocalContext.current
                    CircleIconButton(Icons.AutoMirrored.Filled.OpenInNew, "Open in another player", {
                        controller.openInOtherPlayer(context)
                    })
                }
                if (state.episodes.size > 1) {
                    OptionPicker(
                        "Episode", state.current, state.episodes, { ep -> ep?.let(controller::play) },
                        Modifier.widthIn(min = 160.dp, max = 300.dp),
                        display = { it?.let { ep -> episodeLabel(ep.name) } ?: "" },
                    )
                    controller.nextEpisode()?.let { next ->
                        CircleIconButton(Icons.Filled.SkipNext, "Next episode", { controller.play(next) })
                    }
                }
            }
        }

        // VLC's video covers Media3's buffering spinner: show one on top
        if (controller.vlc != null && state.phase == PlayerPhase.PLAYING && state.stalled) {
            Column(Modifier.align(Alignment.Center), horizontalAlignment = Alignment.CenterHorizontally) {
                CircularProgressIndicator(color = Night.primary)
                if (state.status.problem.isNotEmpty()) {
                    Spacer(Modifier.height(10.dp))
                    Text(state.status.problem, color = Color.White.copy(alpha = 0.8f), fontSize = 13.sp)
                }
            }
        }

        // Connecting / buffering card
        if (state.phase != PlayerPhase.PLAYING) {
            Column(
                Modifier
                    .align(Alignment.Center)
                    .padding(24.dp)
                    .widthIn(max = 420.dp)
                    .clip(RoundedCornerShape(20.dp))
                    .background(Color(0xE60A0E24))
                    .padding(24.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                val s = state.status
                when (state.phase) {
                    PlayerPhase.ERROR -> {
                        Text(state.message, color = p.error, textAlign = TextAlign.Center)
                        Spacer(Modifier.height(14.dp))
                        PillButton("Close", onClose, Modifier.focusRequester(closeFocus), kind = ButtonKind.PRIMARY)
                    }
                    PlayerPhase.CONNECTING -> {
                        CircularProgressIndicator(color = Night.primary)
                        Spacer(Modifier.height(14.dp))
                        Text("Connecting to peers…", color = Color.White)
                        Text("${s.peers} peers · ${formatBytes(s.speedBytes)}/s" + problemSuffix(s.problem), color = Color.White.copy(alpha = 0.7f), fontSize = 13.sp)
                    }
                    else -> {
                        Text(state.current?.let { episodeLabel(it.name) } ?: "Buffering", color = Color.White, textAlign = TextAlign.Center, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Spacer(Modifier.height(12.dp))
                        val fraction = if (s.neededBytes > 0) s.doneBytes.toFloat() / s.neededBytes else 0f
                        MoonProgress(fraction, Modifier.width(280.dp))
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "Buffering ${(fraction * 100).toInt()}% · ${s.peers} peers · ${formatBytes(s.speedBytes)}/s" +
                                problemSuffix(s.problem),
                            color = Color.White.copy(alpha = 0.7f), fontSize = 13.sp,
                        )
                    }
                }
            }
        }
    }
}

/** " · why the stream is stuck", or "" when it isn't. */
private fun problemSuffix(problem: String): String = if (problem.isNotEmpty()) " · $problem" else ""

/** Hide the system bars (and turn phones sideways) while the player is open. */
@Composable
private fun FullscreenEffect(landscape: Boolean) {
    val activity = LocalContext.current as? Activity ?: return
    DisposableEffect(activity) {
        val window = activity.window
        val insets = WindowCompat.getInsetsController(window, window.decorView)
        insets.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        insets.hide(WindowInsetsCompat.Type.systemBars())
        val previous = activity.requestedOrientation
        if (landscape) activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        onDispose {
            insets.show(WindowInsetsCompat.Type.systemBars())
            activity.requestedOrientation = previous
        }
    }
}
