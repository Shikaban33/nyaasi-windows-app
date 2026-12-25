package com.nyaatorrent.player

import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build
import io.github.shikaban33.releasepicker.DecoderEntry
import io.github.shikaban33.releasepicker.DeviceCaps
import io.github.shikaban33.releasepicker.capsFrom
import io.github.shikaban33.releasepicker.isSoftwareCodecName

/**
 * This device's hardware video decoders, read once from MediaCodecList into release-picker's
 * [DeviceCaps] (the "Can this device play it?" warning before Watch, torrent/ReleaseChecks.kt).
 * If reading them fails, everything counts as decodable (no warning).
 */
object DeviceDecoders {
    val caps: DeviceCaps by lazy {
        runCatching { capsFrom(readDecoders()) }.getOrDefault(DeviceCaps.ANY)
    }

    /** Reads the decoders now (off the main thread) so the first Watch doesn't wait for it. */
    fun warmUp() {
        caps
    }

    private fun readDecoders(): List<DecoderEntry> =
        MediaCodecList(MediaCodecList.ALL_CODECS).codecInfos
            .filter { !it.isEncoder }
            .map { DecoderEntry(name = it.name, hardware = isHardware(it), profiles = profilesOf(it)) }

    private fun isHardware(info: MediaCodecInfo): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            info.isHardwareAccelerated
        } else {
            !isSoftwareCodecName(info.name)
        }

    private fun profilesOf(info: MediaCodecInfo): Map<String, Set<Int>> =
        info.supportedTypes.associate { type ->
            val profiles = runCatching {
                info.getCapabilitiesForType(type).profileLevels.map { it.profile }.toSet()
            }.getOrDefault(emptySet())
            type.lowercase() to profiles
        }
}
