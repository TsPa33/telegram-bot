"""One universal mapping from source category names to the CarPot sections.

Oracle, Master and Aleto name their root groups differently (Russian TecDoc labels,
Ukrainian labels, vehicle-specific groups). Cards that were filed while a source
name was unknown sit in the review bucket 'Потребує уточнення'. This module maps any
source root name to one of the twelve sections and moves ONLY cards from the review
bucket into an existing, unambiguous section root. It never creates nodes, never
touches the stock leaf, quantity, price, OEM or article, and records every move.
"""
from sqlalchemy import select

from app.models import Category, DismantlingItem, Part, Vehicle
from app.services.inventory import record, snapshot
from app.services.plan_parts_classification import CATEGORY_ALIASES, classify, normalize

REVIEW = normalize('Потребує уточнення')

SOURCE_ROOTS = {
    'Двигун та його системи': (
        'двигун', 'силовий агрегат', 'головка цилиндра', 'головка циліндра', 'головка блока циліндрів',
        'блок циліндрів', 'кривошипний механізм', 'газорозподіл', 'система змащення', 'смазывание',
        'охолодження', 'охлаждение', 'система охолодження', 'приготовление смеси', 'система подачи воздуха',
        'система подачи топлива', 'система впуску', 'випускна система', 'система выпуска ог',
        'запалювання та свічки розжарювання', 'система зажигания', 'ремінний привід', 'турбокомпресор',
        'система впорскування', 'паливна система'),
    'Трансмісія та привід': (
        'трансмісія', 'автоматическая коробка передач', 'механическая коробка передач', 'коробка передач',
        'головна передача', 'зчеплення та навісні елементи', 'зчеплення', 'сцепление', 'привідні вали',
        'карданний вал'),
    'Підвіска та ходова частина': (
        'ходова частина', 'підвіска', 'подвеска / амортизация', 'подвеска колеса', 'підвіска та колеса',
        'колеса', 'колеса та шини', 'колеса и шины'),
    'Кермове управління': ('рулевое управление', 'кермове управління'),
    'Гальмівна система': ('тормозная система', 'гальмівна система'),
    'Кузов та зовнішні деталі': ('кузов', 'скло та склоочистивачі', 'стекла и стеклоочистители', 'кузовні деталі'),
    'Салон та інтер’єр': ('салон', 'внутренняя отделка', 'внутрішнє оздоблення'),
    'Електрика та електроніка': (
        'електрика', 'система стартера', 'генератор', 'стартер', 'система заряджання', 'система зарядки', 'датчики'),
    'Освітлення': ('освітлення', 'освещение'),
    'Кліматична система': (
        'кондиционер', 'кондиціонер', 'кліматична система', 'отопление / вентиляция', 'опалення та вентиляція'),
    'Системи безпеки': ('безпека', 'системи безпеки', 'пасивна безпека'),
    'Обладнання та витратні матеріали': (
        'техобслуговування й догляд', 'комплектующие', 'комплектуючі', 'прицепное оборудование',
        'причіпна техніка', 'причіпне обладнання', 'обладнання', 'витратні матеріали'),
}
_BY_SOURCE = {normalize(name): section for section, names in SOURCE_ROOTS.items() for name in names}


def section_for(category_name, part_name=''):
    """Section from the source root name; falls back to the conservative single-system name rule."""
    section = _BY_SOURCE.get(normalize(category_name or ''))
    if section:
        return section
    for known in CATEGORY_ALIASES:
        if normalize(known) == normalize(category_name or ''):
            return known
    found = classify(part_name or '')
    return found['section'] if found.get('confidence') == 'rule' and found.get('section') else None


def section_aliases(section):
    return {normalize(x) for x in CATEGORY_ALIASES.get(section, ())} | {normalize(section)}


def refile_vehicle(db, vehicle):
    """Move review-bucket cards of one donor to their section. Returns the number moved."""
    rows = list(db.scalars(select(DismantlingItem).where(
        DismantlingItem.vehicle_id == vehicle.id, DismantlingItem.account_id == vehicle.account_id,
        DismantlingItem.part_id.is_not(None))))
    if not rows:
        return 0
    categories = list(db.scalars(select(Category).where(
        Category.account_id == vehicle.account_id, Category.archived.is_(False))))
    by_id = {c.id: c for c in categories}
    parts = {p.id: p for p in db.scalars(select(Part).where(
        Part.vehicle_id == vehicle.id, Part.account_id == vehicle.account_id, Part.archived.is_(False)).with_for_update())}
    moved = 0
    for row in rows:
        part = parts.get(row.part_id)
        current = by_id.get(part.category_id) if part and part.category_id else None
        if part is None or current is None or normalize(current.name) != REVIEW:
            continue
        section = section_for(row.category_name, row.name)
        if not section:
            continue
        aliases = section_aliases(section)
        roots = [c for c in categories if c.parent_id is None and c.kind == 'category' and normalize(c.name) in aliases]
        if len(roots) != 1:
            continue
        wanted = normalize(row.subcategory_name or '')
        subs = [c for c in categories if c.parent_id == roots[0].id and c.kind == 'subcategory'
                and wanted and wanted != REVIEW and normalize(c.name) == wanted]
        before = snapshot(part)
        part.category_id = roots[0].id
        part.subcategory_id = subs[0].id if len(subs) == 1 else None
        record(db, vehicle.account_id, part, 'part_update', 'Категорію уточнено за каталожним розділом', before,
               after_extra={'automatic_category': True})
        moved += 1
    return moved
