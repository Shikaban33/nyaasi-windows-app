"""Nyaa.si categories and subcategories."""

from enum import Enum

categories = {
    "ANIME": 1,
    "AUDIO": 2,
    "LITERATURE": 3,
    "LIVE_ACTION": 4,
    "PICTURES": 5,
    "SOFTWARE": 6,
}
categoriesNames = {
    "ANIME": "Anime",
    "AUDIO": "Audio",
    "LITERATURE": "Literature",
    "LIVE_ACTION": "Live Action",
    "PICTURES": "Pictures",
    "SOFTWARE": "Software",
}

subcategories = {
    1: {
        1: "Anime Music Video",
        2: "English-translated",
        3: "Non-English-translated",
        4: "Raw",
    },
    2: {1: "Lossless", 2: "Lossy"},
    3: {1: "English-translated", 2: "Non-English-translated", 3: "Raw"},
    4: {
        1: "English-translated",
        2: "Idol/Promotional Video",
        3: "Non-English-translated",
        4: "Raw",
    },
    5: {1: "Graphics", 2: "Photos"},
    6: {1: "Applications", 2: "Games"},
}
