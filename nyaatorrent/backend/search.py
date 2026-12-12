"""Search Nyaa.si through the nyaapy client."""

from nyaapy.nyaasi.nyaa import Nyaa

from nyaatorrent.backend.models import SearchResult


def search(
    category: int, subcategory: int, keyword: str = "", limit: int = 10
) -> list[SearchResult]:
    """Return up to `limit` torrents matching `keyword` in the given category."""
    results = Nyaa().search(keyword=keyword, category=category, subcategory=subcategory)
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
        )
        for t in results[:limit]
    ]
