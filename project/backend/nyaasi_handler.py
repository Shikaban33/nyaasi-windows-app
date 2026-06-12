from nyaapy.nyaasi.nyaa import Nyaa

from project.backend.types import NyasiiResponse


def _torrent_to_model(torrent) -> NyasiiResponse:
    """Convert a Torrent object to a dictionary."""
    return NyasiiResponse(
        name=torrent.name,
        category=torrent.category,
        size=torrent.size,
        seeders=torrent.seeders,
        leechers=torrent.leechers,
        date=torrent.date,
        magnet=torrent.magnet,
        download_url=torrent.download_url,
        url=torrent.url,
    )


def search_by_category(
    category: int, subcategory: int, keyword: str = "", limit: int = 10
):
    """Search torrents by category and subcategory.

    Args:
        category: Main category ID (1-6)
        subcategory: Subcategory ID
        keyword: Search query string
        limit: Maximum number of results to return

    Returns:
        List of torrent dictionaries with readable data
    """
    nyaa = Nyaa()
    results = nyaa.search(keyword=keyword, category=category, subcategory=subcategory)
    return [_torrent_to_model(t) for t in results[:limit]]
