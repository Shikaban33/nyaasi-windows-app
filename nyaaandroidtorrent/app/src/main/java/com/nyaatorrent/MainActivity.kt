package com.nyaatorrent

import android.app.UiModeManager
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Bundle
import android.view.KeyEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.runtime.CompositionLocalProvider
import com.nyaatorrent.ui.AppViewModel
import com.nyaatorrent.ui.NyaaRoot
import com.nyaatorrent.ui.theme.LocalIsTv

class MainActivity : ComponentActivity() {
    private val viewModel: AppViewModel by viewModels()

    /** Sees remote/keyboard keys before the UI does (the player uses it for the D-pad). */
    var keyInterceptor: ((KeyEvent) -> Boolean)? = null

    override fun dispatchKeyEvent(event: KeyEvent): Boolean =
        keyInterceptor?.invoke(event) == true || super.dispatchKeyEvent(event)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val isTv = packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK) ||
            getSystemService(UiModeManager::class.java)?.currentModeType == Configuration.UI_MODE_TYPE_TELEVISION
        setContent {
            CompositionLocalProvider(LocalIsTv provides isTv) {
                NyaaRoot(viewModel)
            }
        }
    }
}
