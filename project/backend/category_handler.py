from project.backend.mappings import categories, categoriesNames, subcategories


def get_categories_names():
    return categoriesNames


def get_categories():
    return categories


def get_subcategories(category_id):
    return subcategories.get(category_id, {})


def get_all_subcategories():
    return subcategories
