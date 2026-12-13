package com.nyaatorrent.ui.screens

import android.view.FocusFinder
import android.view.KeyEvent
import android.view.View
import androidx.media3.common.Player
import androidx.media3.ui.PlayerView

private val DPAD_KEYS = setOf(
    KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN,
    KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT,
    KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER,
)
private val OK_KEYS = setOf(KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER)
private val MEDIA_KEYS = setOf(
    KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_MEDIA_PLAY, KeyEvent.KEYCODE_MEDIA_PAUSE,
    KeyEvent.KEYCODE_MEDIA_FAST_FORWARD, KeyEvent.KEYCODE_MEDIA_REWIND,
    KeyEvent.KEYCODE_MEDIA_STOP, KeyEvent.KEYCODE_MEDIA_NEXT, KeyEvent.KEYCODE_MEDIA_PREVIOUS,
)

/**
 * TV remote handling for the player. The video's controls are classic Views
 * inside Compose, and Compose would otherwise take the D-pad for itself, so
 * keys are routed here first (from the activity):
 *
 * - controls hidden: any D-pad key shows them (left/right also seek)
 * - controls shown: the D-pad moves between the player's buttons (the seek
 *   bar takes left/right), up from the top row goes to the episode bar
 *   (Compose), down from there comes back, OK presses the focused button
 * - media keys always work; Back is left to the app
 *
 * Returns true when the key was handled.
 */
fun handlePlayerRemoteKey(
    event: KeyEvent,
    view: PlayerView,
    player: Player,
    focusTopBar: () -> Boolean,
): Boolean {
    val code = event.keyCode
    val down = event.action == KeyEvent.ACTION_DOWN
    if (code in MEDIA_KEYS) {
        view.dispatchMediaKeyEvent(event)
        view.showController()
        return true
    }
    if (code !in DPAD_KEYS) return false

    if (!view.isControllerFullyVisible) {
        if (down && event.repeatCount == 0) {
            when (code) {
                KeyEvent.KEYCODE_DPAD_LEFT -> player.seekBack()
                KeyEvent.KEYCODE_DPAD_RIGHT -> player.seekForward()
            }
            view.showController()
            view.focusPlayPause()
        }
        return true
    }

    // Controls are shown: keep them up while the remote is in use
    view.showController()
    val focused = view.findFocus()
    if (focused == null || focused === view) {
        // Focus is in the episode bar (Compose): down returns to the controls
        if (code == KeyEvent.KEYCODE_DPAD_DOWN) {
            if (down) view.focusPlayPause()
            return true
        }
        return false
    }
    if (code in OK_KEYS) {
        if (event.action == KeyEvent.ACTION_UP) focused.performClick()
        return true
    }
    // The seek bar moves itself with left/right
    if (focused.dispatchKeyEvent(event)) return true
    if (!down) return true
    val direction = when (code) {
        KeyEvent.KEYCODE_DPAD_UP -> View.FOCUS_UP
        KeyEvent.KEYCODE_DPAD_DOWN -> View.FOCUS_DOWN
        KeyEvent.KEYCODE_DPAD_LEFT -> View.FOCUS_LEFT
        else -> View.FOCUS_RIGHT
    }
    val next = FocusFinder.getInstance().findNextFocus(view, focused, direction)
    when {
        next != null -> next.requestFocus()
        direction == View.FOCUS_UP -> focusTopBar()
    }
    return true
}

private fun PlayerView.focusPlayPause() {
    val button = findViewById<View>(androidx.media3.ui.R.id.exo_play_pause)
    if (button == null || !button.requestFocus()) requestFocus()
}
