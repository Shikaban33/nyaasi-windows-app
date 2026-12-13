"""Search Nyaa.si through the nyaapy client."""

from urllib.parse import quote_plus

from nyaapy.nyaasi.nyaa import Nyaa

from nyaatorrent.backend.models import SearchResult

# Nyaa's "f" parameter
SEARCH_FILTERS: dict[str, int] = {
    "No filter": 0,
    "No remakes": 1,
    "Trusted only": 2,
}


def search(
    category: int,
    subcategory: int,
    keyword: str = "",
    limit: int = 10,
    filters: int = 0,
) -> list[SearchResult]:
    """Return up to `limit` torrents matching `keyword` in the given category
    (0: all), with Nyaa's filter (see SEARCH_FILTERS)."""
    results = Nyaa().search(
        # nyaapy puts the keyword into the URL as is: encode it, so "&" or "#"
        # in a title can't cut the query short or add parameters
        keyword=quote_plus(keyword),
        category=category,
        subcategory=subcategory,
        filters=filters,
    )
    return [
        SearchResult(
            name=t.name,
            category=t.category,
            size=t.size,
            seeders=t.seeders,
            leechers=t.leechers,
            date=t.date,
            magnet=t.magnet,
            download_url=t.download_url,
            url=t.url,
            trusted=getattr(t, "type", "") == "trusted",
            remake=getattr(t, "type", "") == "remake",
        )
        for t in results[:limit]
    ]
