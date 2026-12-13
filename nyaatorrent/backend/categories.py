"""Nyaa.si categories and their subcategories, keyed by display name."""

ALL_CATEGORIES = "All categories"
ALL_SUBCATEGORIES = "All"

CATEGORIES: dict[str, int] = {
    ALL_CATEGORIES: 0,
    "Anime": 1,
    "Audio": 2,
    "Literature": 3,
    "Live Action": 4,
    "Pictures": 5,
    "Software": 6,
}

SUBCATEGORIES: dict[int, dict[str, int]] = {
    1: {
        "Anime Music Video": 1,
        "English-translated": 2,
        "Non-English-translated": 3,
        "Raw": 4,
    },
    2: {"Lossless": 1, "Lossy": 2},
    3: {"English-translated": 1, "Non-English-translated": 2, "Raw": 3},
    4: {
        "English-translated": 1,
        "Idol/Promotional Video": 2,
        "Non-English-translated": 3,
        "Raw": 4,
    },
    5: {"Graphics": 1, "Photos": 2},
    6: {"Applications": 1, "Games": 2},
}


def category_names() -> list[str]:
    return list(CATEGORIES)


def category_id(name: str) -> int:
    """Return the id of a category; unknown names fall back to Anime."""
    return CATEGORIES.get(name, CATEGORIES["Anime"])


def subcategory_names(category: int) -> list[str]:
    """ "All", then the category's subcategories."""
    return [ALL_SUBCATEGORIES, *SUBCATEGORIES.get(category, {})]


def subcategory_id(category: int, name: str) -> int:
    """Return the id of a subcategory; "All" (or an unknown name) is 0."""
    return SUBCATEGORIES.get(category, {}).get(name, 0)
