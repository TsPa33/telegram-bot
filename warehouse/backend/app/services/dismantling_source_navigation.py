"""Display paths from checked source rows without changing OEM row identity."""
from functools import lru_cache
import json
from pathlib import Path

from app.services import unified_catalogue
from app.services.catalogue_format import digest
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


def source_navigation(vehicle):
    from app.services.master_parts_managed import enabled
    if not enabled():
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
            if len(source_path) < 2 or not all(source_path[:2]):
                path = reviewed[2:]
        result[f"car:{payload['car_id']}:product:{pid}"] = (path, [a for a in aliases if a], source_path)
    return result


def display_path(row, paths):
    path, _, raw = paths.get(row.catalog_key, ([], [], [])) if row.source == 'carpot.catalogue.v1' else ([], [], [])
    undefined = ('', None, 'Потребує уточнення')
    category, subcategory = row.category_name, row.subcategory_name
    raw_category_only = raw and category == raw[0] and (len(raw) < 2 or not raw[1]) and subcategory in undefined
    if (category in undefined or raw_category_only) and path and path[0]:
        category = path[0]
    if subcategory in undefined and len(path) > 1 and path[0] == category and path[1]:
        subcategory = path[1]
    return category, subcategory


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
