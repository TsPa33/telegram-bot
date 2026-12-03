"""Display paths from checked source rows without changing OEM row identity."""
from functools import lru_cache
import json
from pathlib import Path

from app.services import unified_catalogue
from app.services.catalogue_format import digest
from app.services.inventory_categories import has_category_label
from app.services.volvo_oem_review import REVIEW, normalized


@lru_cache(maxsize=1)
def xc90_paths():
    path = Path(__file__).resolve().parents[1] / 'data' / 'xc90_107555_navigation.json'
    return json.loads(path.read_text(encoding='utf-8'))


def saved_identity(vehicle):
    saved = unified_catalogue.saved_state(vehicle)
    if not saved:
        return {}
    payload = saved.get('payload') or {}
    if digest(payload) != saved.get('sha256'):
        return {}
    return payload


def source_navigation(vehicle, *, for_receipt=False):
    from app.services.master_parts_managed import enabled
    # Persisting reviewed taxonomy is independent of construction suggestions.
    if not for_receipt and not enabled():
        return {}
    payload = saved_identity(vehicle)
    pilot = (payload.get('manufacturer_id'), payload.get('model_id'), payload.get('car_id')) == (120, 13084, 107555)
    result = {}
    for product in payload.get('categories', []):
        pid = product['product_id']
        source_path = product.get('category_path') or []
        path = source_path
        aliases = [product.get('name_source'), product.get('name_uk')]
        reviewed = xc90_paths().get(str(pid)) if pilot else None
        if reviewed and normalized(reviewed[0]) == normalized(product.get('name_source')):
            aliases.append(reviewed[1])
            extra = REVIEW.get(pid)
            if extra and normalized(extra[0]) == normalized(reviewed[0]):
                aliases.extend([extra[1], *extra[2]])
            if len(source_path) < 2 or not all(map(has_category_label, source_path[:2])):
                path = reviewed[2:]
        result[f"car:{payload['car_id']}:product:{pid}"] = (path, [a for a in aliases if a], source_path)
    return result


def display_path(row, paths):
    path, _, raw = paths.get(row.catalog_key, ([], [], [])) if row.source == 'carpot.catalogue.v1' else ([], [], [])
    category, subcategory = row.category_name, row.subcategory_name
    raw_category_only = (raw and category == raw[0] and (len(raw) < 2 or not has_category_label(raw[1]))
                         and not has_category_label(subcategory))
    if (not has_category_label(category) or raw_category_only) and path and has_category_label(path[0]):
        category = path[0]
    if not has_category_label(subcategory) and len(path) > 1 and path[0] == category and has_category_label(path[1]):
        subcategory = path[1]
    return category, subcategory


def receipt_path(db, vehicle, row):
    if all(map(has_category_label, (row.category_name, row.subcategory_name))):
        return row.category_name, row.subcategory_name
    payload = saved_identity(vehicle)
    taxonomy = unified_catalogue.display_source_taxonomy(db, payload, [row]).get(unified_catalogue.row_product_id(row))
    if taxonomy and all(map(has_category_label, (taxonomy['category'], taxonomy['subcategory']))):
        return taxonomy['category'], taxonomy['subcategory']
    return display_path(row, source_navigation(vehicle, for_receipt=True))


# Presentation-only grouping. Keep the original paths in reconciliation and
# storage. Only collapse aliases if the corresponding full category is present.
def group_display_categories(items):
    aliases = {
        'Кузов': 'Кузов та зовнішні деталі',
        'Двигун': 'Двигун та його системи',
        'Салон': 'Салон та інтер’єр',
        'Інтер’єр / салон': 'Салон та інтер’єр',
        'Салон та інтер\'єр': 'Салон та інтер’єр',
        'Електрика': 'Електрика та електроніка',
        'Трансмісія': 'Трансмісія та привід',
        'Безпека': 'Системи безпеки',
    }
    groups = {item['category'] for item in items}
    for item in items:
        target = aliases.get(item['category'])
        if target in groups:
            item['category'] = target
    return items
