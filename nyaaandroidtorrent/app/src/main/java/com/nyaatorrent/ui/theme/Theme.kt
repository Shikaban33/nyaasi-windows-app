package com.nyaatorrent.ui.theme

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import kotlin.random.Random

/** The moonlit palette from the desktop app: night (dark) and dawn (light). */
@Immutable
data class Palette(
    val dark: Boolean,
    val skyTop: Color,
    val skyMid: Color,
    val skyBottom: Color,
    val halo: Color,
    val star: Color,
    val text: Color,
    val muted: Color,
    val faint: Color,
    val glass: Color,
    val glassHover: Color,
    val glassStrong: Color,
    val edge: Color,
    val edgeStrong: Color,
    val field: Color,
    val popup: Color,
    val primary: Color,
    val primaryHover: Color,
    val onPrimary: Color,
    val moon: Color,
    val rose: Color,
    val ok: Color,
    val warn: Color,
    val error: Color,
)

val Night = Palette(
    dark = true,
    skyTop = Color(0xFF060A1D),
    skyMid = Color(0xFF0F1638),
    skyBottom = Color(0xFF1E1947),
    halo = Color(0xFFC9C2FF),
    star = Color.White,
    text = Color(0xFFE9EBFA),
    muted = Color(0xFF9CA3C9),
    faint = Color(0xFF6B7299),
    glass = Color.White.copy(alpha = 0.055f),
    glassHover = Color.White.copy(alpha = 0.09f),
    glassStrong = Color.White.copy(alpha = 0.12f),
    edge = Color.White.copy(alpha = 0.09f),
    edgeStrong = Color.White.copy(alpha = 0.18f),
    field = Color(0xFF060A1E).copy(alpha = 0.55f),
    popup = Color(0xFF151B3F),
    primary = Color(0xFFB9C2FF),
    primaryHover = Color(0xFFD4DAFF),
    onPrimary = Color(0xFF0B1026),
    moon = Color(0xFFF4DDB0),
    rose = Color(0xFFF5A3C7),
    ok = Color(0xFF7EE0B5),
    warn = Color(0xFFF2C36B),
    error = Color(0xFFF58A8A),
)

val Dawn = Palette(
    dark = false,
    skyTop = Color(0xFFF4F2FC),
    skyMid = Color(0xFFE9E8F8),
    skyBottom = Color(0xFFF8E7E0),
    halo = Color(0xFFFFE3C2),
    star = Color.White,
    text = Color(0xFF1A1E3A),
    muted = Color(0xFF5A6088),
    faint = Color(0xFF8A8FB0),
    glass = Color.White.copy(alpha = 0.60f),
    glassHover = Color.White.copy(alpha = 0.85f),
    glassStrong = Color.White.copy(alpha = 0.80f),
    edge = Color(0xFF1E2250).copy(alpha = 0.08f),
    edgeStrong = Color(0xFF1E2250).copy(alpha = 0.16f),
    field = Color.White.copy(alpha = 0.80f),
    popup = Color.White,
    primary = Color(0xFF4C4FD8),
    primaryHover = Color(0xFF3B3EC4),
    onPrimary = Color.White,
    moon = Color(0xFFC98A2E),
    rose = Color(0xFFD6457F),
    ok = Color(0xFF13915F),
    warn = Color(0xFFB7791F),
    error = Color(0xFFC9384A),
)

val LocalPalette = staticCompositionLocalOf { Night }

/** True when running on a TV (D-pad navigation, 10-foot layout). */
val LocalIsTv = staticCompositionLocalOf { false }

@Composable
fun NyaaTheme(dark: Boolean, content: @Composable () -> Unit) {
    val p = if (dark) Night else Dawn
    val scheme = if (dark) {
        darkColorScheme(
            primary = p.primary, onPrimary = p.onPrimary, background = p.skyMid,
            surface = p.popup, onSurface = p.text, onBackground = p.text,
            surfaceVariant = p.glassStrong, onSurfaceVariant = p.muted,
            outline = p.edgeStrong, error = p.error, secondary = p.moon,
            surfaceContainer = p.popup, surfaceContainerHigh = p.popup,
        )
    } else {
        lightColorScheme(
            primary = p.primary, onPrimary = p.onPrimary, background = p.skyMid,
            surface = p.popup, onSurface = p.text, onBackground = p.text,
            surfaceVariant = p.glassStrong, onSurfaceVariant = p.muted,
            outline = p.edgeStrong, error = p.error, secondary = p.moon,
            surfaceContainer = p.popup, surfaceContainerHigh = p.popup,
        )
    }
    val base = Typography()
    val typography = Typography(
        displaySmall = base.displaySmall.copy(fontWeight = FontWeight.Light, fontSize = 30.sp),
        headlineSmall = base.headlineSmall.copy(fontWeight = FontWeight.Light),
        titleLarge = base.titleLarge.copy(fontWeight = FontWeight.SemiBold, fontSize = 19.sp),
        titleMedium = base.titleMedium.copy(fontWeight = FontWeight.SemiBold),
        bodyMedium = base.bodyMedium,
        labelLarge = base.labelLarge.copy(fontWeight = FontWeight.SemiBold),
    )
    CompositionLocalProvider(LocalPalette provides p) {
        MaterialTheme(colorScheme = scheme, typography = typography, content = content)
    }
}

/** The sky behind every page: a gradient, a soft halo and scattered stars ([plain]: just the gradient). */
@Composable
fun SkyBackground(modifier: Modifier = Modifier, plain: Boolean = false) {
    val p = LocalPalette.current
    // Same stars every time (deterministic), placed as fractions of the screen
    val stars = remember {
        val random = Random(7)
        List(140) { Triple(random.nextFloat(), random.nextFloat(), random.nextFloat()) }
    }
    Canvas(modifier.fillMaxSize()) {
        drawRect(Brush.verticalGradient(listOf(p.skyTop, p.skyMid, p.skyBottom)))
        if (plain) return@Canvas
        drawRect(
            Brush.radialGradient(
                listOf(p.halo.copy(alpha = if (p.dark) 0.16f else 0.45f), Color.Transparent),
                center = Offset(size.width * 0.82f, size.height * 0.12f),
                radius = size.minDimension * 0.75f,
            ),
        )
        if (p.dark) {
            for ((x, y, s) in stars) {
                val radius = 0.6f + s * 1.4f
                drawCircle(
                    p.star.copy(alpha = 0.25f + s * 0.6f),
                    radius = radius,
                    center = Offset(x * size.width, y * size.height * 0.85f),
                )
            }
        }
    }
}

val SectionTitleStyle = TextStyle(fontWeight = FontWeight.SemiBold, fontSize = 17.sp)
