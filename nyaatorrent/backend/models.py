from dataclasses import dataclass


@dataclass(slots=True)
class SearchResult:
    """One torrent from a Nyaa.si search."""

    name: str
    category: str
    size: str
    seeders: int
    leechers: int
    date: str
    magnet: str
    download_url: str
    url: str
    trusted: bool = False  # uploaded by a trusted user (green on Nyaa)
    remake: bool = False  # a re-upload of someone else's release (red on Nyaa)
