"""Oracle PRD, Master key and market title meet in one canonical type. No mocks: the real vocabulary."""
from types import SimpleNamespace

import pytest

from app.services.canonical_rules import (LEX, MASTER_TYPES, PRD_TYPES, SEED_FILE, SEED_ROOTS, TYPES, classify)
from app.services.constructive_identity import type_for_row


def seed():
    for line in SEED_FILE.read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            key, name, path, prds = line.split('|')[:4]
            yield key, name, path, [int(x) for x in prds.split(',') if x.strip().isdigit()]


def kind(title, category, subcategory=''):
    result = classify(dict(title=title, category=category, subcategory=subcategory,
                           manufacturer='Volvo', model='XC90', key='k', sha='s'))
    return result, TYPES.get(result.get('type_id'), {}).get('name')


def test_every_master_key_and_prd_resolves_to_one_existing_canonical_type():
    rows = [r for r in seed() if r[2].partition('/')[0] in SEED_ROOTS]
    assert rows
    for key, name, path, prds in rows:
        assert MASTER_TYPES[key] in TYPES, key
        for prd in prds:
            assert PRD_TYPES[prd] == MASTER_TYPES[key], (key, prd)


def test_no_function_phrase_belongs_to_two_types():
    assert {p for p, rules in LEX.items() if len({r['type_id'] for r in rules}) > 1} == set()


@pytest.mark.parametrize('title,category,expected', [
    ('Накладка арки крыла задняя левая Volvo XC90 16-26 HEV узкий', 'Кузов', 'Накладка колісної арки'),
    ('Переднє крило Volvo XC90', 'Кузов', 'Крило кузова'),
    ('Монітор дисплей навігація Volvo XC90', "Інтер'єр", 'Навігаційний дисплей'),
    ('Накладка порога з підсвічуванням', 'Кузов', 'Накладка порога'),
    ('Щиток приладів Volvo XC90', "Інтер'єр", 'Панель приладів'),
    ('Водяний насос', 'Охолодження', 'Насос охолоджувальної рідини'),
])
def test_market_titles_land_on_the_shared_type(title, category, expected):
    result, name = kind(title, category)
    assert result['quality'] == 'verified_rule' and name == expected


def test_distinct_functions_stay_distinct():
    a = kind('Датчик температури охолоджувальної рідини', 'Двигун')[1]
    b = kind('Датчик положення колінчастого вала', 'Двигун')[1]
    assert not (a and a == b)
    assert kind('Компресор', 'Двигун')[0].get('type_id') is None  # several compressors: never guessed


def test_plan_rows_use_their_own_exact_link():
    key = next(k for k, _, _, _ in seed() if k in MASTER_TYPES)
    master = SimpleNamespace(source='carpot.master', catalog_key='', plan_v3={'snapshot': {
        'source': [{'kind': 'master_construction', 'master_key': key}]}})
    assert type_for_row(master) == MASTER_TYPES[key]
    unknown = SimpleNamespace(source='carpot.master', catalog_key='', plan_v3={'snapshot': {
        'source': [{'kind': 'master_construction', 'master_key': 'no-such-key'}]}})
    assert type_for_row(unknown) is None
    prd, tid = next(iter(PRD_TYPES.items()))
    oracle = SimpleNamespace(source='carpot.catalogue.v1', catalog_key=f'car:107555:product:{prd}', plan_v3={})
    assert type_for_row(oracle) == tid
    manual = SimpleNamespace(source='manual', catalog_key='', plan_v3={})
    assert type_for_row(manual) is None
