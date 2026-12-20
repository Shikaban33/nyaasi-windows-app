package com.nyaatorrent.torrent

import com.nyaatorrent.data.SearchResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Episode order (sortEpisodes, used by StreamSession.videoFilesOf), VideoFile names, Nyaa .torrent URLs. */
class EpisodeOrderTest {
    private fun v(index: Int, path: String) = VideoFile(index, path, 100)

    @Test
    fun episodesSortByPathIgnoringCase() {
        val files = listOf(
            v(0, "Show/[G] Show - 03.mkv"),
            v(1, "Show/[G] Show - 01.mkv"),
            v(2, "show/[G] Show - 02.mkv"),
        )
        assertEquals(listOf(1, 2, 0), sortEpisodes(files).map { it.index })
    }

    @Test
    fun folderOrderComesFirst() {
        val files = listOf(v(0, "Show/S2/E01.mkv"), v(1, "Show/S1/E02.mkv"), v(2, "Show/S1/E01.mkv"))
        assertEquals(listOf(2, 1, 0), sortEpisodes(files).map { it.index })
    }

    /**
     * Current behaviour, not a goal: there is no natural sort, so unpadded
     * numbers sort as text ("10" before "2"). Releases zero-pad episode
     * numbers, so this rarely shows. Change this test if natural sort is added.
     */
    @Test
    fun unpaddedNumbersSortAsText() {
        val files = listOf(v(0, "Show - 2.mkv"), v(1, "Show - 10.mkv"), v(2, "Show - 1.mkv"))
        assertEquals(listOf(2, 1, 0), sortEpisodes(files).map { it.index })
    }

    @Test
    fun sortIsStableForEqualPaths() {
        val files = listOf(v(5, "A.mkv"), v(3, "a.mkv"))
        assertEquals(listOf(5, 3), sortEpisodes(files).map { it.index })
    }

    @Test
    fun videoFileNameStripsFolders() {
        assertEquals("E01.mkv", VideoFile(0, "Show/S1/E01.mkv", 1).name)
        assertEquals("E01.mkv", VideoFile(0, "Show\\S1\\E01.mkv", 1).name)
        assertEquals("E01.mkv", VideoFile(0, "E01.mkv", 1).name)
    }

    // ── EpisodeList.torrentUrl ───────────────────────────────────────────────

    private fun result(url: String) = SearchResult(name = "x", magnet = "magnet:?xt=urn:btih:x", url = url)

    @Test
    fun torrentUrlFromNyaaViewPage() {
        assertEquals("https://nyaa.si/download/123.torrent", EpisodeList.torrentUrl(result("https://nyaa.si/view/123")))
        assertEquals(
            "https://sukebei.nyaa.si/download/9.torrent",
            EpisodeList.torrentUrl(result("https://sukebei.nyaa.si/view/9")),
        )
        assertEquals("https://nyaa.si/download/123.torrent", EpisodeList.torrentUrl(result("  https://nyaa.si/view/123#c  ")))
    }

    @Test
    fun torrentUrlOnlyFromNyaaOverHttps() {
        assertNull(EpisodeList.torrentUrl(result("http://nyaa.si/view/123")))
        assertNull(EpisodeList.torrentUrl(result("https://evil.example/view/123")))
        assertNull(EpisodeList.torrentUrl(result("https://nyaa.si.evil.example/view/123")))
        assertNull(EpisodeList.torrentUrl(result("")))
    }
}
