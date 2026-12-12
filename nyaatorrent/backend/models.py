from pydantic import BaseModel


class SearchResult(BaseModel):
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
