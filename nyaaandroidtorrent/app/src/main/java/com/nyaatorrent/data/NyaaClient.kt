package com.nyaatorrent.data

import android.util.Xml
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.Request
import org.xmlpull.v1.XmlPullParser
import org.xmlpull.v1.XmlPullParserException
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Locale

/**
 * Searches Nyaa.si through its RSS feed: the same results as the website,
 * as structured XML (info hash, size, seeders...) instead of scraped HTML.
 */
object NyaaClient {
    private const val BASE_URL = "https://nyaa.si/"

    suspend fun search(
        query: String,
        category: String,
        subcategory: String,
        filter: SearchFilter,
        sort: SortOption,
    ): List<SearchResult> = withContext(Dispatchers.IO) {
        val url = BASE_URL.toHttpUrl().newBuilder()
            .addQueryParameter("page", "rss")
            .addQueryParameter("q", query.trim())
            .addQueryParameter("c", Categories.code(category, subcategory))
            .addQueryParameter("f", filter.param.toString())
            .addQueryParameter("s", sort.param)
            .addQueryParameter("o", "desc")
            .build()
        val request = Request.Builder().url(url).build()
        Http.client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) throw IOException("Nyaa answered HTTP ${response.code}")
            val body = response.body.string()
            // A 200 that isn't RSS (captive portal, Cloudflare page) makes the parser
            // throw XmlPullParserException, which callers (catching IOException) miss
            try {
                parse(body)
            } catch (e: XmlPullParserException) {
                throw IOException("Nyaa sent something that isn't a search feed", e)
            }
        }
    }

    private val rssDate = SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss Z", Locale.US)
    private val shortDate = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    @Synchronized // the date formats are not thread-safe
    private fun parse(xml: String): List<SearchResult> {
        val parser = Xml.newPullParser()
        parser.setFeature(XmlPullParser.FEATURE_PROCESS_NAMESPACES, false)
        parser.setInput(xml.reader())
        val results = mutableListOf<SearchResult>()
        var fields: MutableMap<String, String>? = null
        var tag = ""
        while (parser.next() != XmlPullParser.END_DOCUMENT) {
            when (parser.eventType) {
                XmlPullParser.START_TAG -> {
                    tag = parser.name
                    if (tag == "item") fields = mutableMapOf()
                }
                XmlPullParser.TEXT -> fields?.merge(tag, parser.text) { a, b -> a + b }
                XmlPullParser.END_TAG -> {
                    if (parser.name == "item") fields?.let { toResult(it) }?.let(results::add)
                    if (parser.name == "item") fields = null
                    tag = ""
                }
            }
        }
        return results
    }

    /** One feed item's fields (tag name -> text) as a result; null without a title or hash. Unit-tested. */
    internal fun toResult(f: Map<String, String>): SearchResult? {
        val name = f["title"]?.trim().orEmpty()
        val hash = f["nyaa:infoHash"]?.trim().orEmpty()
        if (name.isEmpty() || hash.isEmpty()) return null
        val date = f["pubDate"]?.trim().orEmpty()
        return SearchResult(
            name = name,
            category = f["nyaa:category"]?.trim().orEmpty(),
            size = f["nyaa:size"]?.trim().orEmpty(),
            seeders = f["nyaa:seeders"]?.trim()?.toIntOrNull() ?: 0,
            leechers = f["nyaa:leechers"]?.trim()?.toIntOrNull() ?: 0,
            downloads = f["nyaa:downloads"]?.trim()?.toIntOrNull() ?: 0,
            date = runCatching { shortDate.format(rssDate.parse(date)!!) }.getOrDefault(date),
            magnet = buildMagnet(hash, name),
            url = f["guid"]?.trim().orEmpty(),
            trusted = f["nyaa:trusted"]?.trim() == "Yes",
            remake = f["nyaa:remake"]?.trim() == "Yes",
        )
    }
}
