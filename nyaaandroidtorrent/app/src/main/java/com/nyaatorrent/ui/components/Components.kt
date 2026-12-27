package com.nyaatorrent.ui.components

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import kotlinx.coroutines.launch
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInParent
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.nyaatorrent.ui.theme.LocalIsTv
import com.nyaatorrent.ui.theme.LocalPalette

val CardShape = RoundedCornerShape(18.dp)
val PillShape = RoundedCornerShape(50)

/**
 * A visible focus ring that grows slightly: how you see where you are with a
 * TV remote (D-pad). Put it before `clickable`.
 */
fun Modifier.focusRing(shape: Shape = PillShape, grow: Float = 1.04f): Modifier = composed {
    var focused by remember { mutableStateOf(false) }
    val p = LocalPalette.current
    val scale by animateFloatAsState(if (focused) grow else 1f, label = "focus")
    this
        .onFocusChanged { focused = it.hasFocus }
        .graphicsLayer {
            scaleX = scale
            scaleY = scale
        }
        // Text colour (near-white at night) stands out on every surface,
        // including the filled primary buttons
        .border(
            BorderStroke(if (focused) 3.dp else 0.dp, if (focused) p.text else Color.Transparent),
            shape,
        )
}

/**
 * Lets the D-pad leave a single-line text field: a text field otherwise keeps
 * up/down for itself, which traps a TV remote inside it.
 */
fun Modifier.dpadExits(): Modifier = composed {
    val focusManager = LocalFocusManager.current
    onPreviewKeyEvent { event ->
        if (event.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
        when (event.key) {
            Key.DirectionDown -> focusManager.moveFocus(FocusDirection.Down)
            Key.DirectionUp -> focusManager.moveFocus(FocusDirection.Up)
            else -> false
        }
    }
}

/**
 * A text field that, on TV, opens the keyboard only when you press OK on it:
 * a plain text field grabs focus and pops the keyboard up the moment the
 * remote passes over it. On phones the field is used as is.
 */
@Composable
fun KeyboardOnSelect(
    modifier: Modifier = Modifier,
    shape: Shape = PillShape,
    field: @Composable (Modifier) -> Unit,
) {
    if (!LocalIsTv.current) {
        field(modifier.dpadExits())
        return
    }
    var editing by remember { mutableStateOf(false) }
    val fieldFocus = remember { FocusRequester() }
    val scope = rememberCoroutineScope()
    val startEditing = {
        editing = true
        scope.launch {
            withFrameNanos { }
            runCatching { fieldFocus.requestFocus() }
        }
        Unit
    }
    Box(
        modifier
            .focusRing(shape, grow = 1.02f)
            .clip(shape)
            .clickable(onClick = startEditing),
    ) {
        field(
            Modifier
                .fillMaxWidth()
                .focusRequester(fieldFocus)
                .focusProperties { canFocus = editing }
                .onFocusChanged { if (editing && !it.isFocused) editing = false }
                .dpadExits(),
        )
        if (!editing) {
            // A click from an air-mouse remote lands on the (locked) field and
            // would be lost: catch it on top. Not a focus stop of its own.
            Box(Modifier.matchParentSize().pointerInput(Unit) { detectTapGestures { startEditing() } })
        }
    }
}

@Composable
fun GlassCard(
    modifier: Modifier = Modifier,
    highlighted: Boolean = false,
    onClick: (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val p = LocalPalette.current
    var m = modifier
        .clip(CardShape)
        .background(if (highlighted) p.glassHover else p.glass)
        .border(1.dp, if (highlighted) p.primary.copy(alpha = 0.45f) else p.edge, CardShape)
    if (onClick != null) m = Modifier.focusRing(CardShape, grow = 1.01f).then(m).clickable(onClick = onClick)
    Column(m.padding(horizontal = 16.dp, vertical = 14.dp), content = content)
}

enum class ButtonKind { PRIMARY, GLASS, DANGER }

@Composable
fun PillButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    kind: ButtonKind = ButtonKind.GLASS,
    icon: ImageVector? = null,
    enabled: Boolean = true,
    compact: Boolean = false,
) {
    val p = LocalPalette.current
    val (bg, fg, edge) = when (kind) {
        ButtonKind.PRIMARY -> Triple(p.primary, p.onPrimary, p.primary)
        ButtonKind.GLASS -> Triple(p.glassStrong, p.text, p.edgeStrong)
        ButtonKind.DANGER -> Triple(p.error.copy(alpha = 0.14f), p.error, p.error.copy(alpha = 0.5f))
    }
    Row(
        modifier
            .focusRing()
            .clip(PillShape)
            .background(if (enabled) bg else bg.copy(alpha = 0.4f))
            .border(1.dp, edge, PillShape)
            .clickable(enabled = enabled, onClick = onClick)
            .heightIn(min = if (compact) 34.dp else 40.dp)
            .padding(horizontal = if (compact) 14.dp else 18.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        if (icon != null) {
            Icon(icon, null, tint = fg, modifier = Modifier.size(18.dp))
            Spacer(Modifier.width(6.dp))
        }
        Text(text, color = fg, style = MaterialTheme.typography.labelLarge, maxLines = 1)
    }
}

@Composable
fun HeartButton(favorite: Boolean, onClick: () -> Unit, modifier: Modifier = Modifier) {
    val p = LocalPalette.current
    Box(
        modifier
            .focusRing(RoundedCornerShape(12.dp))
            .clip(RoundedCornerShape(12.dp))
            .background(if (favorite) p.rose.copy(alpha = 0.14f) else Color.Transparent)
            .border(1.dp, if (favorite) p.rose.copy(alpha = 0.47f) else p.faint.copy(alpha = 0.3f), RoundedCornerShape(12.dp))
            .clickable(onClick = onClick)
            .size(width = 44.dp, height = 36.dp),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            if (favorite) Icons.Filled.Favorite else Icons.Filled.FavoriteBorder,
            contentDescription = if (favorite) "Remove from favorites" else "Add to favorites",
            tint = if (favorite) p.rose else p.faint,
            modifier = Modifier.size(18.dp),
        )
    }
}

@Composable
fun Badge(text: String, color: Color) {
    Text(
        text,
        color = color,
        fontSize = 12.sp,
        fontWeight = FontWeight.Medium,
        modifier = Modifier
            .clip(PillShape)
            .background(color.copy(alpha = 0.13f))
            .border(1.dp, color.copy(alpha = 0.35f), PillShape)
            .padding(horizontal = 10.dp, vertical = 3.dp),
    )
}

@Composable
fun PageTitle(text: String, subtitle: String? = null) {
    val p = LocalPalette.current
    Column(Modifier.padding(bottom = 14.dp)) {
        Text(text, style = MaterialTheme.typography.displaySmall, color = p.text)
        if (subtitle != null) Text(subtitle, color = p.muted, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier, trailing: String? = null) {
    val p = LocalPalette.current
    Row(modifier.padding(vertical = 8.dp), verticalAlignment = Alignment.Bottom) {
        Text(text, color = p.text, style = MaterialTheme.typography.titleMedium)
        if (trailing != null) {
            Spacer(Modifier.width(10.dp))
            Text(trailing, color = p.muted, style = MaterialTheme.typography.bodyMedium)
        }
    }
}

@Composable
fun Hint(text: String, modifier: Modifier = Modifier, color: Color = LocalPalette.current.muted) {
    Text(text, color = color, style = MaterialTheme.typography.bodyMedium, modifier = modifier)
}

/** A labelled field that opens a list of options (works with touch and D-pad). */
@Composable
fun <T> OptionPicker(
    label: String,
    value: T,
    options: List<T>,
    onSelect: (T) -> Unit,
    modifier: Modifier = Modifier,
    display: (T) -> String = { it.toString() },
) {
    val p = LocalPalette.current
    var open by remember { mutableStateOf(false) }
    // A long list (the player's 300+ episodes) opens at the chosen option, a couple of
    // options above it, instead of at the first one. Where to scroll comes from the
    // chosen item's own layout (items can wrap to two lines).
    val menuScroll = rememberScrollState()
    var chosenScrollY by remember(value) { mutableStateOf<Int?>(null) }
    LaunchedEffect(open, chosenScrollY) {
        val y = chosenScrollY
        if (open && y != null) menuScroll.scrollTo(y.coerceAtLeast(0))
    }
    Box(modifier) {
        Column(
            Modifier
                .focusRing(RoundedCornerShape(14.dp), grow = 1.02f)
                .clip(RoundedCornerShape(14.dp))
                .background(p.field)
                .border(1.dp, p.edge, RoundedCornerShape(14.dp))
                .clickable { open = true }
                .padding(horizontal = 14.dp, vertical = 8.dp)
                .fillMaxWidth(),
        ) {
            Text(label, color = p.faint, fontSize = 11.sp)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    display(value), color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Icon(Icons.Filled.ArrowDropDown, null, tint = p.muted)
            }
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }, scrollState = menuScroll) {
            options.forEach { option ->
                DropdownMenuItem(
                    modifier = if (option == value) {
                        Modifier.onGloballyPositioned { c ->
                            chosenScrollY = (c.positionInParent().y - 2 * c.size.height).toInt()
                        }
                    } else {
                        Modifier
                    },
                    text = {
                        Text(
                            display(option),
                            color = if (option == value) p.primary else p.text,
                            fontWeight = if (option == value) FontWeight.SemiBold else FontWeight.Normal,
                        )
                    },
                    onClick = {
                        open = false
                        onSelect(option)
                    },
                )
            }
        }
    }
}

/** A slim progress bar with the moonlit gradient. */
@Composable
fun MoonProgress(fraction: Float, modifier: Modifier = Modifier, height: Dp = 6.dp) {
    val p = LocalPalette.current
    Box(
        modifier
            .fillMaxWidth()
            .height(height)
            .clip(PillShape)
            .background(p.glassStrong),
    ) {
        Box(
            Modifier
                .fillMaxWidth(fraction.coerceIn(0f, 1f))
                .height(height)
                .clip(PillShape)
                .background(androidx.compose.ui.graphics.Brush.horizontalGradient(listOf(p.primary, p.rose))),
        )
    }
}

/** The crescent moon (brand mark). */
@Composable
fun MoonMark(size: Dp, modifier: Modifier = Modifier, color: Color = LocalPalette.current.moon) {
    Canvas(modifier.size(size)) {
        val r = this.size.minDimension / 2
        val path = Path().apply {
            addOval(androidx.compose.ui.geometry.Rect(Offset(r, r), r))
        }
        val cut = Path().apply {
            addOval(androidx.compose.ui.geometry.Rect(Offset(r * 1.45f, r * 0.7f), r * 0.85f))
        }
        val moon = Path.combine(androidx.compose.ui.graphics.PathOperation.Difference, path, cut)
        drawPath(moon, color)
    }
}

@Composable
fun Chip(text: String, color: Color = LocalPalette.current.muted) {
    val p = LocalPalette.current
    Text(
        text,
        color = color,
        fontSize = 12.sp,
        modifier = Modifier
            .clip(PillShape)
            .background(p.glassStrong)
            .padding(horizontal = 10.dp, vertical = 4.dp),
    )
}

@Composable
fun CircleIconButton(icon: ImageVector, description: String, onClick: () -> Unit, modifier: Modifier = Modifier) {
    val p = LocalPalette.current
    Box(
        modifier
            .focusRing(CircleShape)
            .clip(CircleShape)
            .background(p.glassStrong)
            .clickable(onClick = onClick)
            .size(40.dp),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, description, tint = p.text, modifier = Modifier.size(20.dp))
    }
}
