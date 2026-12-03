"""One constructive function for every source: other word order, brand noise, unknown taxonomy.

The type only names a function. It never confirms fitment, side, OEM or price.
"""
import pytest

from app.services.canonical_rules import SYNONYMS, TYPES, classify


def match(title, category='', subcategory=''):
    return classify(dict(title=title, category=category, subcategory=subcategory,
                         manufacturer='Volvo', model='XC90', key='k', sha='s'))


def name(result):
    return TYPES.get(result.get('type_id'), {}).get('name')


@pytest.mark.parametrize('title,category,expected', [
    ('Щітка склоочисника Bosch Aerotwin 600мм', 'Кузов', 'Щітка склоочисника'),
    ('Амортизатор Sachs передній', 'Підвіска та кермове управління', 'Амортизатор'),
    ('Поліклиновий ремінь Gates 6PK1550', 'Двигун', 'Ремінь приводу навісного обладнання'),
    ('Обгінна муфта генератора', 'Двигун та його системи', 'Обгінна муфта генератора'),
    ('Осушувач кондиціонера', 'Клімат', 'Осушувач кондиціонера'),
    ('Диск колісний R17', 'Колеса', 'Колісний диск'),
    ('Акумулятор 60Ah Varta Blue', 'Двигун', 'Акумулятор низької напруги'),
])
def test_common_parts_get_their_function_from_names_and_unknown_or_related_sections(title, category, expected):
    result = match(title, category)
    assert result['quality'] == 'verified_rule' and name(result) == expected


@pytest.mark.parametrize('title,category', [
    ('Генератор 12-24', 'Електрика'),
    ('Генератор імпульсів', 'Електрика'),
    ('Генератор компресора', 'Електрика'),
    ('Клема акумулятор', 'Електрика'),
    ('Камера огляду', 'Електрика'),
])
def test_extra_words_or_unexplained_numbers_still_block_a_type(title, category):
    assert not match(title, category).get('type_id')


@pytest.mark.parametrize('title,category', [
    ('Амортизатор', 'Гальмівна система'),
    ('Компресор кондиціонера Denso 447190', 'Кузов'),
])
def test_a_section_that_contradicts_the_function_is_not_relaxed(title, category):
    assert match(title, category)['quality'] != 'verified_rule'


def test_every_synonym_target_exists_exactly_once():
    for item in SYNONYMS['synonyms']:
        targets = [tid for tid, t in TYPES.items()
                   if t['name'] == item['type'] and (item.get('category') is None or t['category'] == item['category'])]
        assert len(targets) == 1, item['type']
