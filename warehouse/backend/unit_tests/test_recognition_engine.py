"""CP-01 Part Recognition Engine 2.0: unit, negative and regression tests (pure, no database)."""
import hashlib
import json

import pytest

from app.recognition import attributes, audit, collective, equivalents, guards, lexicon, oem
from app.recognition.access import ROLES, permissions_of
from app.recognition.benchmark import load_gold, run
from app.recognition.engine import RecognitionEngine, Sources


@pytest.fixture(scope="module")
def eng():
    return RecognitionEngine(Sources())


def rec(eng, title, make="VOLVO", model="XC90 II", oem_="", paths=()):
    return eng.recognise_offer(dict(source="test", article="t", title=title, manufacturer=make, model=model, oem=oem_, paths=list(paths)))


def auto(r):
    return r["type"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE")


def name(r):
    return equivalents.canonical(r["type"]["name"]) if r["type"].get("name") else None


# ---------------------------------------------------------------- data files
def test_lexicon_and_equivalents_targets_exist(eng):
    assert lexicon.validate(eng.lexicon, set(eng.by_name)) == []
    assert equivalents.validate(set(eng.by_name)) == []


def test_versions_are_pinned(eng):
    v = eng.versions
    assert v["engine"].startswith("carpot.recognition.engine.2")
    assert v["lexicon_sha256"] == hashlib.sha256(lexicon.FILE.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    assert len(eng.version_key) == 16


# ---------------------------------------------------------------- package control examples (section 11)
@pytest.mark.parametrize("title", ["Drive Unit задній Volvo XC40 Recharge", "Привід задній drive unit Volvo EX40",
                                   "Балансир заднього редуктора Volvo XC90 16-25", "Шків колінчастого вала демпфер Volvo XC90"])
def test_drive_unit_and_dampers_are_not_shock_absorbers(eng, title):
    r = rec(eng, title)
    assert r["type"].get("name") not in ("Амортизатор", "Стійка підвіски")


def test_c_pillar_trim_panel_type_side_level(eng):
    r = rec(eng, "Накладка задньої стійки нижня ліва Volvo XC90 16-26 чорна Б/В")
    assert auto(r) and name(r) == "Обшивка стійки кузова"
    a = r["attributes"]
    assert (a["side"], a["vertical"]) == ("left", "lower")
    assert a["pillar"].startswith("rear")          # C or D is never guessed
    r2 = rec(eng, "Body C-Pillar Trim Panel left lower Volvo XC90")
    assert r2["attributes"]["pillar"] == "C" and r2["attributes"]["side"] == "left"


def test_front_and_rear_doors_are_different_positions(eng):
    f = rec(eng, "Двері передні ліві Volvo XC90 16-26 у зборі")
    r = rec(eng, "Двері задні ліві Volvo XC90 16-26 у зборі")
    assert name(f) == name(r) == "Двері"
    assert f["attributes"]["position"] == "front" and r["attributes"]["position"] == "rear"
    assert f["master"]["placement_key"] != r["master"]["placement_key"]


def test_filter_housing_element_and_assembly_are_distinct(eng):
    assert name(rec(eng, "Корпус повітряного фільтра Volvo XC90 16-22 T5")) == "Корпус повітряного фільтра"
    assert name(rec(eng, "Фільтр повітряний Volvo XC90 новий")) == "Повітряний фільтр"
    r = rec(eng, "Фільтр повітряний у зборі з корпусом Volvo XC90")
    assert not (auto(r) and name(r) == "Повітряний фільтр")


@pytest.mark.parametrize("title,expected", [
    ("Двигун Volvo XC90 16-17 B4204T27 2.0T 112к", "Двигун у зборі"),
    ("Блок циліндрів Volvo XC90 B4204T27", "Блок циліндрів"),
    ("Головка блока циліндрів у зборі Volvo XC90 B4204T27", "Головка блока циліндрів"),
])
def test_engine_assembly_block_and_head_are_separate(eng, title, expected):
    r = rec(eng, title)
    assert auto(r) and name(r) == expected


def test_short_block_has_no_master_type_and_is_not_engine(eng):
    r = rec(eng, "Short block двигуна Volvo XC90 B4204T27")
    assert not auto(r)
    assert r["master"]["proposal"]["name"].startswith("Короткий блок")


# ---------------------------------------------------------------- extended negatives
@pytest.mark.parametrize("title,forbidden", [
    ("Петля дверей багажника ліва Volvo XC40", "Петля дверей"),
    ("Замок дверей багажника Volvo XC40 електро", "Замок дверей"),
    ("Обшивка дверей багажника права Volvo XC90", "Обшивка дверей"),
    ("Скло дверей багажника Volvo XC90", "Скло дверей"),
    ("Кнопка відкривання дверей багажника салонна", "Двері"),
    ("Пружина скоби супорта передня ліва", "Пружина підвіски"),
    ("Насос оливний акпп Audi A4 B9", "Масляний насос"),
    ("Піддон оливний акпп Audi Q5", "Масляний піддон"),
    ("Амортизатор капота правий Audi A4", "Амортизатор"),
    ("Амортизатор дверей багажника лівий електро", "Газовий упор кришки багажника"),
    ("Датчик температури у пічці VW Tiguan", "Датчик зовнішньої температури"),
    ("Кронштейн бампера передній лівий", "Бампер"),
    ("Скло панорами заднє Audi A6", "Люк даху"),
    ("Подушка радіатора верхня ліва Honda Accord", "Опора двигуна"),
    ("Подушка двигуна права Volvo XC90", "Подушка безпеки"),
    ("Компресор пневмопідвіски Volvo XC90", "Компресор кондиціонера"),
    ("Обшивка арки права під 3 ряд", "Підкрилок"),
    ("Абсорбер переднього бампера Audi A5", "Гідроблок гальмівної системи"),
])
def test_negative_pairs(eng, title, forbidden):
    r = rec(eng, title, make="AUDI", model="A4")
    assert r["type"].get("name") != forbidden


@pytest.mark.parametrize("title,expected", [
    ("Замок дверей багажника Volvo XC40 електро", "Замок кришки багажника"),
    ("Скло дверей багажника Volvo XC90 тонування", "Заднє скло"),
    ("Амортизатор дверей багажника лівий Volvo XC90 електро", "Електродвигун привода кришки багажника"),
    ("Амортизатор капота правий Audi A4", "Газовий упор капота"),
    ("Пружина скоби супорта передня ліва", "Пружина гальмівного супорта"),
])
def test_context_rules_choose_the_right_function(eng, title, expected):
    r = rec(eng, title)
    assert auto(r) and name(r) == equivalents.canonical(expected)


def test_consumables_are_rejected_not_typed(eng):
    r = rec(eng, "Олива трансмісійна Volvo ATF 1л Новий оригінал")
    assert r["type"]["status"] == "REJECTED" and r["type"]["kind"] == "consumable"


def test_unknown_function_is_unresolved_not_guessed(eng):
    r = rec(eng, "Щось незрозуміле xyz Volvo XC90")
    assert r["type"]["status"] == "UNRESOLVED" and r["type"]["type_id"] is None


# ---------------------------------------------------------------- attributes
def test_contradicting_side_is_a_conflict():
    a = attributes.extract("Фара ліва права Volvo XC90")
    assert a["side"] == "unknown" and any(c.startswith("side:") for c in a["conflicts"])


def test_missing_attributes_are_unknown_and_driver_is_a_role():
    a = attributes.extract("Мотор регулювання водійського сидіння")
    assert a["side"] == "unknown" and a["role"] == "driver" and a["position"] == "unknown"


def test_gearbox_word_is_not_a_front_position():
    assert attributes.extract("Коробка передач АКПП TG-81SC AWD")["position"] == "unknown"


def test_central_lock_is_not_a_center_side():
    a = attributes.extract("Кнопка центрального замка передня права")
    assert a["side"] == "right" and a["center"] is False


def test_assembly_kit_and_pillar_letters():
    assert attributes.extract("Двері у зборі передні праві")["unit"] == "assembly"
    assert attributes.extract("Болт колісний 5шт")["kit"] is True
    assert attributes.extract("Накладка передньої стійки верхня ліва")["pillar"] == "A"
    assert attributes.extract("Накладка центральної стійки нижня")["pillar"] == "B"


# ---------------------------------------------------------------- OEM resolver
def test_oem_keeps_raw_and_leading_zeros():
    e = oem.parse("0 123 456 789", "BMW")[0]
    assert e.raw == "0 123 456 789" and e.code == "0123456789" and e.key == "BMW:0123456789"


def test_oem_formatting_only_and_scope_by_make():
    a, b = oem.parse("31 420.295", "VOLVO")[0], oem.parse("31420295", "AUDI")[0]
    assert a.code == b.code == "31420295" and a.key != b.key
    assert a.format_ok is True and b.format_ok is False


def test_oem_several_numbers_and_foreign_numbers():
    es = oem.parse("31420295, 32348989", "VOLVO")
    assert [e.code for e in es] == ["31420295", "32348989"] and all("one_of_several" in e.flags for e in es)
    assert "aftermarket_article_format" in oem.parse("0 986 479 123", "VOLVO")[0].flags
    assert not oem.usable(oem.parse("+380501234567", "VOLVO")[0])
    assert any(f.startswith("format_of:") and "VAG" in f for f in oem.parse("4M0 823 029 A", "VOLVO")[0].flags)


def test_cross_reference_is_directed_never_identity():
    r = oem.relation("31420295", "32348989", scope="VOLVO", kind="supersession", source="partsbond-epc")
    assert r["identity"] is False and r["source"] != r["target"] and r["direction"] == "replaced_by"


# ---------------------------------------------------------------- independent dimensions
def test_type_can_be_certain_while_oem_and_fitment_are_not(eng):
    r = rec(eng, "Стартер Volvo XC60 18-21 T5", oem_="")
    assert auto(r) and r["oem"]["status"] == "UNRESOLVED"
    assert r["compatibility"]["level"] == "generation" and r["compatibility"]["status"] == "CANDIDATE"


# ---------------------------------------------------------------- collective analysis
def test_copies_do_not_add_support_and_self_is_excluded():
    idx = collective.CollectiveIndex()
    for art, phrase in (("1", "стартер volvo"), ("2", "стартер volvo"), ("3", "стартер volvo xc60"), ("4", "own title")):
        idx.add("VOLVO:31", source="aleto", article=art, phrase=phrase, type_name="Стартер", side="unknown")
    s = idx.summary(["VOLVO:31"], exclude_article="4", exclude_phrase="own title")
    assert s["independent_listings"] == 2 and s["votes"] == {"Стартер": 2} and s["sources"] == ["aleto"]


def test_collective_fills_a_silent_title_only_with_enough_listings():
    idx = collective.CollectiveIndex()
    for i in range(3):
        idx.add("VOLVO:31000001", source="aleto", article=str(i), phrase=f"стартер {i}", type_name="Стартер", side="unknown")
    e = RecognitionEngine(Sources(collective=idx))
    r = e.recognise_offer(dict(source="aleto", article="x", title="Запчастина 31000001 Volvo", manufacturer="VOLVO", model="XC90", oem="31000001", paths=[]))
    assert r["type"]["status"] == "HIGH_CONFIDENCE" and r["type"]["name"] == "Стартер" and r["type"]["basis"] == "collective_oem"


# ---------------------------------------------------------------- guards
def test_head_guard_blocks_another_function():
    assert guards.check("Листова ресора", ["кронштейн", "ресори", "ливий"], source="market_classifier")
    assert not guards.check("Кронштейн ресори", ["кронштейн", "ресори", "ливий"], source="market_classifier")
    assert guards.check("Петля дверей", ["петля", "дверей", "багажника"], source="shared_rules")


# ---------------------------------------------------------------- reference set integrity
def test_gold_set_is_frozen_and_split_by_oem():
    items = load_gold()
    assert len(items) == 500 and sum(i["ref"]["usable"] for i in items) == 496
    dev = {(i["manufacturer"], oem.code_of(i["oem"])) for i in items if i["split"] == "dev"}
    test = {(i["manufacturer"], oem.code_of(i["oem"])) for i in items if i["split"] == "test"}
    assert not dev & test


def test_new_engine_beats_old_on_dev_without_critical_errors():
    _, out = run("dev", ("old", "new"))
    old, new = out["old"]["metrics"], out["new"]["metrics"]
    assert new["identified"] > old["identified"]
    assert new["precision"] >= 0.95 and new["side_wrong_among_accepted"] == 0


# ---------------------------------------------------------------- audit + access
def test_audit_redacts_secrets():
    v = audit.redact(dict(password="x", nested=dict(api_key="y", ok="z"), note="token -----BEGIN RSA PRIVATE KEY----- abc"))
    assert v["password"] == "[redacted]" and v["nested"]["api_key"] == "[redacted]" and v["nested"]["ok"] == "z"
    assert "PRIVATE KEY" not in v["note"]


def test_workspace_roles_grant_nothing(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", "admin-1")
    monkeypatch.setenv("WAREHOUSE_RECOGNITION_ROLES", "staff-1:recognition_viewer,staff-2:no_such_role")
    assert permissions_of("client-owner")[0] == set()
    assert permissions_of("staff-2")[0] == set()
    assert permissions_of("staff-1")[0] == ROLES["recognition_viewer"]
    assert "changes.apply" in permissions_of("admin-1")[0]


def test_fuzzy_candidates_are_never_automatic():
    pytest.importorskip("rapidfuzz")
    e = RecognitionEngine(Sources(), use_fuzzy=True)
    r = e.recognise_offer(dict(source="t", article="t", title="Стартр генератрний Volvo", manufacturer="VOLVO", model="XC90", oem="", paths=[]))
    assert r["type"]["status"] not in ("VERIFIED", "HIGH_CONFIDENCE")


@pytest.mark.parametrize("title,expected", [
    ("Модуль srs airbag комп'ютер подушок безпеки Audi A3 8V Б/В", "Блок керування подушками безпеки"),
    ("Сидіння водійське Audi A3 з airbag, електричне, підігрів", "Сидіння"),
    ("Торпедо передня панель без AIRBAG Audi A4 B9 чорна", "Торпедо"),
    ("Турбіна Audi A5 F5 2.0T 85к з трубками Б/В", "Турбокомпресор"),
    ("Подушка безпеки airbag у кермо водійська Audi A6", "Подушка безпеки керма"),
])
def test_regressions_found_in_mass_review(eng, title, expected):
    r = rec(eng, title, make="AUDI", model="A4")
    assert auto(r) and name(r) == equivalents.canonical(expected)


@pytest.mark.parametrize("title,forbidden", [
    ("Трубка ЕГР Honda Accord 13-17 3.5 Б/В", "Клапан EGR"),
    ("Кришка колінчастого вала задня Honda Civic X FC 1.5T Б/В", "Колінчастий вал"),
    ("Датчик радіатора кондиціонера Audi A5 F5 17-25 Б/В", "Конденсатор кондиціонера"),
    ("Блок керування роздавальною коробкою Audi A6 C8 19-25 Б/В", "Роздавальна коробка"),
    ("Накладка обрамлення ПТФ ліва Audi Q3 8U 15-15 Б/В", "Протитуманна фара"),
    ("Трубка пневмопідвіски блок клапанів-пневмоподушка задня права Audi Q5", "Пневмоподушка підвіски"),
])
def test_2_0_3_head_guard_for_rules_without_first_word(eng, title, forbidden):
    """Found in the unlabelled corpus (holdout sets excluded): a rule without a first-word condition fired on the dependent word."""
    r = rec(eng, title, make="AUDI", model="A4")
    assert not (auto(r) and r["type"].get("name") == forbidden)


@pytest.mark.parametrize("title,expected", [
    ("Трубка подачі оливи турбіни Audi Q8 3.0T Б/В", "Маслопровід турбокомпресора"),
    ("Обшивка дверей задня права Alfa Romeo Giulia 17-24 чорна, підлокітник чорна", "Обшивка дверей"),
    ("Подушка радіатора кондиціонера верхня права Honda Clarity гума Б/В", "Кріплення радіатора"),
])
def test_2_0_3_keeps_correct_decisions(eng, title, expected):
    r = rec(eng, title, make="AUDI", model="A4")
    assert auto(r) and name(r) == equivalents.canonical(expected)


@pytest.mark.parametrize("title,proposed", [
    ("Обшивка спинки водійського сидіння Acura ILX шкіра чорна Б/В", "Оббивка сидіння"),
    ("Заглушка полозка пасажирського сидіння передня ліва Alfa Romeo Giulia", "Накладка полозка сидіння"),
    ("Заглушка Isofix заднього ряду сидінь Audi A5 F5 5D чорна Б/В", "Накладка кріплення ISOFIX"),
    ("Підлокітник обшивки дверей передній лівий Audi A6 C8 чорна шкіра", "Підлокітник обшивки дверей"),
])
def test_2_0_3_seat_and_door_components_are_not_forced_into_one_type(eng, title, proposed):
    # without the CP-01.8 proposed types: no automatic type, a new-type proposal (the 2.0.3 contract)
    base = RecognitionEngine(Sources(), use_proposed_types=False)
    r = rec(base, title, make="AUDI", model="A4")
    assert not auto(r) and r["master"]["proposal"]["name"] == proposed
    # with them: the function is named by its own proposed type, never forced into another type; Master stays a candidate
    r2 = rec(eng, title, make="AUDI", model="A4")
    if auto(r2):
        assert r2["master"]["scope"] == "proposed_type" and r2["master"]["status"] == "CANDIDATE"
        assert r2["type"]["name"] == proposed     # each function gets its own proposed type (CP-01.9: upholstery too)
