from project.backend.category_handler import (
    get_all_subcategories,
    get_categories,
    get_categories_names,
)
from project.backend.downloader import download_by_magnet
from project.backend.nyaasi_handler import search_by_category

if __name__ == "__main__":
    categories = get_categories()
    print("Categories:")
    print(categories)
    categories_names = get_categories_names()
    print("Categories names:")
    print(categories_names)
    all_subcategories = get_all_subcategories()
    print("All subcategories:")
    print(all_subcategories)
    print("Searching for torrents...")
    responses = search_by_category(
        category=1, subcategory=2, keyword="Frieren", limit=1
    )
    for response in responses:
        magnet = response.magnet
        print(magnet, "\n")
        # print(response, "\n")
        download_by_magnet(magnet, r"C:\USER\TEST DOWNLOADS")
