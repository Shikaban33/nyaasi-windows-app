package com.nyaatorrent.ui.screens

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import coil3.compose.AsyncImage
import com.nyaatorrent.data.AniList
import com.nyaatorrent.ui.components.focusRing
import kotlinx.coroutines.delay
import kotlin.math.PI
import kotlin.math.sin

private const val CLICKS_NEEDED = 10
private const val CLICK_GAP_MS = 1500L

/** A little secret: tap the moon 10 times quickly. */
@Stable
class EasterEggState {
    var unlocked by mutableStateOf(false)
        private set
    var revealed by mutableStateOf(false)
    private var count = 0
    private var last = 0L

    fun tap() {
        val now = System.currentTimeMillis()
        count = if (now - last < CLICK_GAP_MS) count + 1 else 1
        last = now
        if (count >= CLICKS_NEEDED) {
            count = 0
            unlocked = true
        }
    }
}

@Composable
fun rememberEasterEgg() = remember { EasterEggState() }

@Composable
fun EasterEggLayer(egg: EasterEggState) {
    if (!egg.unlocked) return
    // The picture is fetched as soon as the egg appears, so the reveal is instant
    val cover by produceState<String?>(null) {
        value = runCatching { AniList.details("Gintama")?.coverUrl }.getOrNull()
    }
    Box(Modifier.fillMaxSize().safeDrawingPadding(), contentAlignment = Alignment.BottomEnd) {
        Egg(Modifier.padding(end = 22.dp, bottom = 96.dp)) { egg.revealed = true }
    }
    if (egg.revealed) {
        Dialog(onDismissRequest = { egg.revealed = false }) {
            Column(
                Modifier
                    .clip(RoundedCornerShape(26.dp))
                    .background(Color(0xEB121634))
                    .clickable { egg.revealed = false }
                    .padding(28.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                AsyncImage(
                    model = cover,
                    contentDescription = "Gintama",
                    contentScale = ContentScale.Crop,
                    modifier = Modifier
                        .clip(RoundedCornerShape(18.dp))
                        .background(Color.White.copy(alpha = 0.07f))
                        .size(width = 220.dp, height = 312.dp),
                )
                Spacer(Modifier.height(16.dp))
                Text("Best anime", color = Color(0xFFF4F1FF), fontSize = 30.sp, fontWeight = FontWeight.Light)
                Text("tap anywhere to close", color = Color(0x96C8C4EB), fontSize = 12.sp)
            }
        }
    }
}

/** A painted egg that pops in and wobbles every few seconds. */
@Composable
private fun Egg(modifier: Modifier, onClick: () -> Unit) {
    val pop = remember { Animatable(0f) }
    val wobble = remember { Animatable(0f) }
    LaunchedEffect(Unit) {
        pop.animateTo(1f, spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessLow))
        while (true) {
            wobble.snapTo(0f)
            wobble.animateTo(1f, tween(900))
            delay(2300)
        }
    }
    Canvas(
        modifier
            .focusRing(RoundedCornerShape(50))
            .clip(RoundedCornerShape(50))
            .clickable(onClick = onClick)
            .size(width = 60.dp, height = 76.dp),
    ) {
        val t = wobble.value
        val angle = 12f * sin(t * PI.toFloat() * 4) * (1 - t)
        val w = size.width * 0.82f
        val h = size.height * 0.86f
        val bottom = Offset(size.width / 2, size.height - 4)
        drawOval(
            Brush.radialGradient(listOf(Color(0x5A000000), Color.Transparent), center = bottom, radius = w / 2),
            topLeft = Offset(bottom.x - w / 2, bottom.y - 6), size = Size(w, 10f),
        )
        scale(pop.value, pivot = bottom) {
            rotate(angle, pivot = bottom) {
                val left = bottom.x - w / 2
                val top = bottom.y - h
                val egg = Path().apply {
                    moveTo(bottom.x, top)
                    cubicTo(left + w * 0.86f, top, left + w, top + h * 0.55f, left + w, top + h * 0.66f)
                    cubicTo(left + w, top + h * 0.88f, left + w * 0.78f, top + h, bottom.x, top + h)
                    cubicTo(left + w * 0.22f, top + h, left, top + h * 0.88f, left, top + h * 0.66f)
                    cubicTo(left, top + h * 0.55f, left + w * 0.14f, top, bottom.x, top)
                    close()
                }
                drawPath(egg, Brush.verticalGradient(listOf(Color(0xFFFFF8EC), Color(0xFFF2DCC4)), startY = top, endY = top + h))
                clipPath(egg) {
                    val band = Path().apply {
                        val steps = 8
                        moveTo(left, top + h * 0.45f)
                        for (i in 0..steps) lineTo(left + w * i / steps, top + h * (if (i % 2 == 1) 0.5f else 0.4f))
                        for (i in steps downTo 0) lineTo(left + w * i / steps, top + h * (if (i % 2 == 1) 0.36f else 0.26f))
                        close()
                    }
                    drawPath(band, Color(0xFFA99CFF))
                    val dot = Color(0xFFFF9FC0)
                    drawCircle(dot, 3.2f * density, Offset(left + w * 0.28f, top + h * 0.18f))
                    drawCircle(dot, 2.4f * density, Offset(left + w * 0.68f, top + h * 0.13f))
                    drawCircle(dot, 3.6f * density, Offset(left + w * 0.75f, top + h * 0.8f))
                    drawCircle(dot, 2.8f * density, Offset(left + w * 0.36f, top + h * 0.86f))
                    drawOval(Color.White.copy(alpha = 0.47f), Offset(left + w * 0.22f, top + h * 0.2f), Size(10f * density, 18f * density))
                }
            }
        }
    }
}
