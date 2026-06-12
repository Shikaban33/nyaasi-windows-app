from pydantic import BaseModel


class NyasiiResponse(BaseModel):
    name: str
    category: str
    size: str
    seeders: int
    leechers: int
    date: str
    magnet: str
    download_url: str
    url: str
