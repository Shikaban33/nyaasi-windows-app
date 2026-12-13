package com.nyaatorrent.ui.screens

import android.graphics.Color
import android.graphics.Typeface
import androidx.media3.ui.CaptionStyleCompat
import androidx.media3.ui.SubtitleView

/**
 * The one subtitle look, for both players (the usual fansub style): white
 * semi-bold text, a thick black outline, no background box, a bit larger
 * than the players' default size.
 */
private const val SIZE_FACTOR = 1.2f

/**
 * libVLC options for the subtitle look (passed to VlcPlayer by PlayerController).
 * They style plain-text subtitles (SRT and the like); ASS subtitles go through
 * libass and keep the look the release gave them.
 */
val VLC_SUBTITLE_OPTIONS: List<String> = listOf(
    "--freetype-color=16777215", // white
    "--freetype-bold",
    "--freetype-outline-color=0", // black
    "--freetype-outline-opacity=255",
    "--freetype-outline-thickness=6", // VLC's "Thick" (choices: 0, 2, 4, 6)
    "--freetype-shadow-opacity=0",
    "--freetype-background-opacity=0",
    "--sub-text-scale=${(100 * SIZE_FACTOR).toInt()}",
)

/**
 * Media3's subtitle view in the same look. The cues' own styling (ASS colors,
 * positions) still applies on top; their font sizes don't, so the size is the
 * same for every release.
 */
fun SubtitleView.applySubtitleStyle() {
    setApplyEmbeddedStyles(true)
    setApplyEmbeddedFontSizes(false)
    setStyle(
        CaptionStyleCompat(
            Color.WHITE,
            Color.TRANSPARENT, // no box behind the text
            Color.TRANSPARENT, // nor behind the lines
            CaptionStyleCompat.EDGE_TYPE_OUTLINE,
            Color.BLACK,
            Typeface.create("sans-serif-medium", Typeface.BOLD),
        ),
    )
    setFractionalTextSize(SubtitleView.DEFAULT_TEXT_SIZE_FRACTION * SIZE_FACTOR)
}
