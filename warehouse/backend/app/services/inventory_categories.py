"""Effective stock category IDs. Missing taxonomy is independent of fitment."""

from sqlalchemy import and_, case, func, select

from app.models import Category, Part


UNCLASSIFIED_LABELS = ("", "потребує уточнення", "без класифікації", "без категорії", "без підкатегорії")


def has_category_label(label):
    return (label or "").strip().casefold() not in UNCLASSIFIED_LABELS


def inventory_category_path():
    active = (
        Category.account_id == Part.account_id,
        Category.archived.is_(False),
        func.lower(func.btrim(Category.name)).not_in(UNCLASSIFIED_LABELS),
    )
    root = select(Category.id).where(
        *active, Category.id == Part.category_id, Category.kind == "category", Category.parent_id.is_(None),
    ).exists()
    subcategory = select(Category.id).where(
        *active, Category.id == Part.subcategory_id, Category.kind == "subcategory", Category.parent_id == Part.category_id,
    ).exists()
    return case((root, Part.category_id)), case((and_(root, subcategory), Part.subcategory_id))
