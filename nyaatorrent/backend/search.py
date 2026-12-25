"""Search Nyaa.si through its RSS feed (stdlib only).

Same request and fields as the nyaapy client this replaced (nyaapy 0.7:
anime_site.search, parser.parse_nyaa_rss, magnet.magnet_builder), but with a
timeout, so a stalled nyaa.si fails the search instead of hanging it.
"""

from __future__ import annotations

import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlencode

from nyaatorrent.backend.models import SearchResult

NYAA_URL = "https://nyaa.si"
USER_AGENT = "NyaaTorrent"
TIMEOUT = 15  # seconds, per connect/read
NYAA_NS = {"nyaa": "https://nyaa.si/xmlns/nyaa"}

# Trackers added to every magnet link (nyaapy's magnet_builder list)
TRACKERS = (
    "http://nyaa.tracker.wf:7777/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
)

# Nyaa's "f" parameter
SEARCH_FILTERS: dict[str, int] = {
    "No filter": 0,
    "No remakes": 1,
    "Trusted only": 2,
}


def search_url(
    category: int,
    subcategory: int,
    keyword: str = "",
    filters: int = 0,
    base_url: str = NYAA_URL,
) -> str:
    """The RSS search URL, newest first (nyaapy's: f, c, q, s=id, o=desc,
    page=rss). urlencode quotes the keyword, so "&" or "#" in a title can't
    cut the query short or add parameters."""
    query = urlencode(
        {
            "f": filters,
            "c": f"{category}_{subcategory}",
            "q": keyword,
            "s": "id",
            "o": "desc",
            "page": "rss",
        }
    )
    return f"{base_url}/?{query}"


def magnet_link(info_hash: str, title: str) -> str:
    """A magnet link with the torrent's name and Nyaa's usual trackers."""
    link = f"magnet:?xt=urn:btih:{info_hash}&" + urlencode(
        {"dn": title}, quote_via=quote
    )
    for tracker in TRACKERS:
        link += "&" + urlencode({"tr": tracker})
    return link


def _int(text: str | None) -> int:
    try:
        return int(text or 0)
    except ValueError:
        return 0


def parse_rss(data: bytes | str, limit: int | None = None) -> list[SearchResult]:
    """SearchResults from a Nyaa RSS feed. Raises ValueError on a feed that
    isn't XML (an error page, a cut-off download)."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"Nyaa.si sent an unreadable search feed ({exc})") from exc
    results = []
    for item in root.iterfind("channel/item"):
        if limit is not None and len(results) >= limit:
            break
        title = item.findtext("title", "")
        info_hash = item.findtext("nyaa:infoHash", "", NYAA_NS)
        if not info_hash:
            continue  # nothing to stream or download
        remake = item.findtext("nyaa:remake", "", NYAA_NS) == "Yes"
        trusted = item.findtext("nyaa:trusted", "", NYAA_NS) == "Yes"
        results.append(
            SearchResult(
                name=title,
                category=item.findtext("nyaa:categoryId", "", NYAA_NS),
                size=item.findtext("nyaa:size", "", NYAA_NS),
                seeders=_int(item.findtext("nyaa:seeders", None, NYAA_NS)),
                leechers=_int(item.findtext("nyaa:leechers", None, NYAA_NS)),
                date=item.findtext("pubDate", ""),
                magnet=magnet_link(info_hash, title),
                download_url=item.findtext("link", ""),
                url=item.findtext("guid", ""),
                # a remake is never shown as trusted (nyaapy's one "type")
                trusted=trusted and not remake,
                remake=remake,
            )
        )
    return results


def search(
    category: int,
    subcategory: int,
    keyword: str = "",
    limit: int = 10,
    filters: int = 0,
) -> list[SearchResult]:
    """Return up to `limit` torrents matching `keyword` in the given category
    (0: all), with Nyaa's filter (see SEARCH_FILTERS). Raises ConnectionError
    when nyaa.si can't be reached or doesn't answer within TIMEOUT."""
    request = urllib.request.Request(
        search_url(category, subcategory, keyword, filters),
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = response.read()
    except urllib.error.HTTPError as exc:
        raise ConnectionError(f"Nyaa.si search failed: {exc}") from exc
    except OSError as exc:  # URLError, TimeoutError, resets
        reason = getattr(exc, "reason", None) or exc
        raise ConnectionError(f"Nyaa.si search failed: {reason}") from exc
    return parse_rss(data, limit)
