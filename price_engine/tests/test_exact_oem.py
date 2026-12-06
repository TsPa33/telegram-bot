"""Universal rules of exact-number matching (Data Studio 1.0). Several makes, part types and title languages."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from price_engine import contract, matching
from price_engine.engine import Policy, PriceEngine
from price_engine.sources import Store, StudioData

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
UNTYPED = "2cb67d83-32e9-5c35-b208-2e61599a5499"  # no type in the Master list: point search of an unknown part
STARTER = matching.type_of(2)


def card(article, title, oem, uah, usd, condition="Б/В", days=3, category="", subcategory=""):
    return dict(source_article=article, part_name=title, oem=oem, price_uah=uah, price_usd=usd, condition=condition, category=category,
                subcategory=subcategory, source_url=f"https://aleto.ua/ua/detail/{article}/", observed_at=(NOW - timedelta(days=days)).isoformat())


def studio(path, maker, model, catalogue, parts=(), crawl=()):
    """parts: Studio 1.x rows. crawl: Studio 2.0 rows (offer per digest, every sighting with its page and time)."""
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE jobs(id INTEGER PRIMARY KEY, manufacturer TEXT, model TEXT, catalogue TEXT);
            CREATE TABLE parts(job_id INTEGER, page TEXT, article TEXT, payload TEXT);
            CREATE TABLE crawl_offers(job_id INTEGER, digest TEXT, article TEXT, payload TEXT);
            CREATE TABLE crawl_observations(job_id INTEGER, page TEXT, digest TEXT, category TEXT, subcategory TEXT, observed_at TEXT);""")
        db.execute("INSERT INTO jobs VALUES (1,?,?,?)", (maker, model, catalogue))
        for r in parts:
            db.execute("INSERT INTO parts VALUES (1,?,?,?)", (catalogue, r["source_article"], json.dumps(r, ensure_ascii=False)))
        for i, (r, pages) in enumerate(crawl):
            payload = {k: v for k, v in r.items() if k not in ("observed_at", "category", "subcategory")}
            db.execute("INSERT INTO crawl_offers VALUES (1,?,?,?)", (f"d{i}", r["source_article"], json.dumps(payload, ensure_ascii=False)))
            for page in pages:
                db.execute("INSERT INTO crawl_observations VALUES (1,?,?,?,?,?)", (page, f"d{i}", r["category"], r["subcategory"], r["observed_at"]))
    return path


def engine(path):
    return PriceEngine(StudioData([path]), Store(path.with_name("cache.sqlite3")), None, Policy(), lambda: NOW)


def ask(**values):
    base = dict(canonical_type_id=UNTYPED, name="Деталь", oem=[], manufacturer="Volvo", model="XC90", generation="II (256)", year=2016)
    return contract.PriceRequest.model_validate({**base, **values})


@pytest.mark.parametrize("maker, model, catalogue, title", [
    ("VOLVO", "XC90", "https://aleto.ua/ua/car/volvo-xc90-16-/", "АКПП у зборі Volvo XC90 16-22 TG-81SC AWD T6 129к Б/В"),
    ("AUDI", "Q7", "https://aleto.ua/ua/car/audi-q7-4m-15-/", "АКПП в сборе Audi Q7 4M 3.0 TDI 0D5 Б/У"),          # Russian
    ("BMW", "X5", "https://aleto.ua/ua/car/bmw-x5-g05-18-/", "Automatic gearbox BMW X5 G05 8HP Б/В"),           # English
])
def test_exact_number_is_accepted_although_the_title_type_is_not_recognised(tmp_path, maker, model, catalogue, title):
    rows = [card(str(i), title, "GBX-100" + maker[0], f"{30000 + i * 1000}.00", f"{660 + i * 22}.00") for i in range(3)]
    result = engine(studio(tmp_path / "s.sqlite3", maker, model, catalogue, parts=rows)).run(
        ask(manufacturer=maker.title(), model=model, oem=["GBX-100" + maker[0]], name="Автоматична коробка передач", year=2019))
    m = result["market_reference"]
    assert m["accepted"] == 3 and result["tiers"]["exact_oem"] == 3 and m["recommended"] == "31000.00"
    assert all("oem_only" in e["flags"] or e["tier"] == "exact_oem" for e in result["evidence"])


def test_exact_number_with_a_recognised_other_part_is_still_rejected(tmp_path):
    rows = [card("1", "Генератор Volvo XC90 16-22 T6 Б/В", "31407197", "4000.00", "88.00", subcategory="Генератор"),
            card("2", "Стартер Volvo XC90 16-22 Б/В", "31407197", "2275.00", "50.00", subcategory="Стартер")]
    result = engine(studio(tmp_path / "s.sqlite3", "VOLVO", "XC90", "https://aleto.ua/ua/car/volvo-xc90-16-/", parts=rows)).run(
        ask(canonical_type_id=STARTER, name="Стартер", oem=["31407197"]))
    assert [e["article"] for e in result["evidence"]] == ["2"]
    assert {r["reason"] for r in result["rejections"]} == {"other_type"}


def test_conditions_are_never_mixed(tmp_path):
    rows = [card("1", "Амортизатор передній лівий Volvo XC90 16-17 Б/В", "31451830", "3000.00", "66.00"),
            card("2", "Амортизатор передній лівий Volvo XC90 16-17 Новий аналог", "31451830", "3777.00", "83.00", condition="Новий аналог"),
            card("3", "Амортизатор передній лівий Volvo XC90 16-17 іржавий Б/В дефект", "31451830", "1500.00", "33.00", condition="Б/В дефект"),
            card("4", "Амортизатор передній лівий Volvo XC90 16-17 Новий оригінал", "31451830", "9000.00", "198.00", condition="Новий оригінал"),
            card("5", "Амортизатор передній лівий Volvo XC90 16-17 на з/ч Б/В", "31451830", "500.00", "11.00")]
    path = studio(tmp_path / "s.sqlite3", "VOLVO", "XC90", "https://aleto.ua/ua/car/volvo-xc90-16-/", parts=rows)
    base = dict(name="Амортизатор передній лівий", oem=["31451830"], placement=dict(side="left", position="front"))
    used = engine(path).run(ask(**base))
    assert [e["article"] for e in used["evidence"]] == ["1"]
    assert {r["reason"]: r["count"] for r in used["rejections"]} == dict(new_analogue=1, other_condition=2, sold_for_parts=1)
    damaged = engine(path).run(ask(condition="damaged", **base))
    assert [e["article"] for e in damaged["evidence"]] == ["3"]
    new = engine(path).run(ask(condition="new_original", **base))
    assert [e["article"] for e in new["evidence"]] == ["4"]


def test_another_number_does_not_dilute_an_exact_answer(tmp_path):
    rows = [card("1", "Насадка глушника права Volvo XC90 19-20 T6 із заслінкою Б/В", "31493402", "5915.00", "130.00"),
            card("2", "Насадка глушника права Volvo XC90 16-21 на бампері, хром Б/В", "31353398", "2048.00", "45.00"),
            card("3", "Насадка глушника права Volvo XC90 16-22 T6, T8 Б/В", "31405443", "2048.00", "45.00"),
            card("4", "Насадка глушника права Volvo XC90 16-22 Б/В", "", "2100.00", "46.00")]
    path = studio(tmp_path / "s.sqlite3", "VOLVO", "XC90", "https://aleto.ua/ua/car/volvo-xc90-16-/", parts=rows)
    result = engine(path).run(ask(name="Насадка глушника права", oem=["31493402"], placement=dict(side="right")))
    assert sorted(e["article"] for e in result["evidence"]) == ["1", "4"]
    assert {r["reason"]: r["count"] for r in result["rejections"]}["other_number"] == 2


def test_a_bare_unit_is_not_priced_as_an_assembly(tmp_path):
    rows = [card("1", "Двигун Volvo XC90 16-17 B4204T27 2.0T T6 136к Б/В", "36012527", "109200.00", "2400.00"),
            card("2", "Блок циліндрів голий Volvo XC90 16-17 B4204T27 T6 2.0T Б/В", "36012527", "13650.00", "300.00")]
    path = studio(tmp_path / "s.sqlite3", "VOLVO", "XC90", "https://aleto.ua/ua/car/volvo-xc90-16-/", parts=rows)
    result = engine(path).run(ask(name="Двигун у зборі", oem=["36012527"]))
    assert [e["article"] for e in result["evidence"]] == ["1"]
    assert "other_assembly" in {r["reason"] for r in result["rejections"]}


def test_crawl_data_is_read_and_one_card_on_two_language_pages_is_one_offer(tmp_path):
    root = "https://aleto.ua/ua/car/volvo-xc90-16-/"
    offer = card("375007", "Насадка глушника права Volvo XC90 19-20 T6 із заслінкою Б/В", "31493402", "5915.00", "130.00",
                 category="Вихлопна система", subcategory="Насадка глушника")
    path = studio(tmp_path / "s.sqlite3", "VOLVO", "XC90", root, crawl=[(offer, [root + "exhaust/", root.replace("/ua/", "/") + "exhaust/"])])
    data = StudioData([path]).offers("Volvo")
    assert list(data.by_article) == ["375007"] and len(data.pages["375007"]) == 2
    result = engine(path).run(ask(name="Насадка глушника права", oem=["31493402"], placement=dict(side="right")))
    assert result["market_reference"]["accepted"] == 1 and result["market_reference"]["recommended"] == "5915.00"
