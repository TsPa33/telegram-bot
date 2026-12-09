"""Universal market title classifier: any make, Ukrainian and Russian wording, nothing guessed when a title names no single function."""
import pytest

from app.services import market_classifier as m
from app.services.canonical_rules import TYPES

MAKES = ("volvo", "audi", "bmw", "toyota", "mercedes", "skoda", "volkswagen", "kia", "hyundai", "polestar", "xc60", "xc90", "q7", "x5")


def name(title, **kw):
    r = m.classify_offer(title, manufacturer=kw.get("manufacturer", ""), model=kw.get("model", ""))
    return TYPES[r["type_id"]]["name"] if r["type_id"] else None, r["basis"], r["place"]


@pytest.mark.parametrize("title,maker,model,expected", [
    ("Парктронік заднього бампера Audi Q7 15-19 Б/В", "AUDI", "Q7", "Датчик паркування"),
    ("Парктроник переднего бампера BMW X5 G05 Новый оригинал", "BMW", "X5", "Датчик паркування"),
    ("Патрубок інтеркулера Toyota RAV4 19-23", "TOYOTA", "RAV4", "Патрубок наддувного повітря"),
    ("Мотор стеклоподъемника передний левый Skoda Octavia A7", "SKODA", "OCTAVIA", "Мотор склопідіймача"),
    ("Амортизатор кришки багажника правий Kia Sportage 16-21", "KIA", "SPORTAGE", "Газовий упор кришки багажника"),
    ("Блок керування двигуном Hyundai Tucson 2.0", "HYUNDAI", "TUCSON", "Блок керування двигуном"),
    ("Важіль передній нижній лівий Volkswagen Tiguan", "VOLKSWAGEN", "TIGUAN", "Важіль підвіски"),
])
def test_the_same_wording_is_read_for_every_make(title, maker, model, expected):
    assert name(title, manufacturer=maker, model=model)[0] == expected


def test_a_title_naming_no_single_function_is_not_guessed():
    for title in ("Четверть задняя правая Audi A6 C8", "Стартер-генератор BMW 530e", "Накладка бічна BMW X5", "Датчик подушки Volvo XC60"):
        assert name(title)[0] is None, title


def test_the_place_stated_in_the_title_is_kept_and_contradictions_leave_it_unknown():
    assert name("Важіль верхній передній лівий Audi Q7")[2]["side"] == "left"
    assert name("Важіль передній лівий правий Audi Q7")[2]["side"] == "unknown"


def test_reviewed_beginnings_name_existing_types_and_no_make_or_model():
    assert m.ALIASES and all(t is None or t in TYPES for t in m.ALIASES.values())
    assert not {w for key in m.ALIASES for w in key} & set(MAKES)
