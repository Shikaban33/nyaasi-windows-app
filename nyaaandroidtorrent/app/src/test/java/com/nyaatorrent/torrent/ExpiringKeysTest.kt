package com.nyaatorrent.torrent

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [ExpiringKeys], TorrentWarmer's hold on torrents a download is being added
 * for. Guards: a torrent discarded for a download was warmed again when
 * warm() ran after discard() but before the download manager registered the
 * download's handle.
 */
class ExpiringKeysTest {
    @Test
    fun aKeyIsHeldUntilItsTimeIsUp() {
        val keys = ExpiringKeys(ttlMs = 60_000)
        keys.add("a", now = 1_000)
        assertTrue(keys.contains("a", now = 1_000))
        assertTrue(keys.contains("a", now = 60_999))
        assertFalse(keys.contains("a", now = 61_000))
        // Gone for good once expired
        assertFalse(keys.contains("a", now = 1_000))
    }

    @Test
    fun otherKeysAreNotHeld() {
        val keys = ExpiringKeys(ttlMs = 60_000)
        keys.add("a", now = 0)
        assertFalse(keys.contains("b", now = 0))
    }

    @Test
    fun addingAgainExtendsTheHold() {
        val keys = ExpiringKeys(ttlMs = 60_000)
        keys.add("a", now = 0)
        keys.add("a", now = 50_000)
        assertTrue(keys.contains("a", now = 100_000))
        assertFalse(keys.contains("a", now = 110_000))
    }

    @Test
    fun expiredKeysAreDroppedOnAdd() {
        val keys = ExpiringKeys(ttlMs = 1_000)
        keys.add("a", now = 0)
        keys.add("b", now = 5_000)
        assertFalse(keys.contains("a", now = 500))
        assertTrue(keys.contains("b", now = 5_500))
    }
}
