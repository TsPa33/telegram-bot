"""Universal constructive engine: no database, no network. Run with --noconftest."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.services import canonical_rules as cr
from app.services.constructive_compare import compare
from app.services.constructive_contract import to_contract_v1
from app.services.constructive_engine import DATA, ProfileError, generate, main, master, validate, validate_catalogue
from app.services.data_engine import validate_contract
from app.services.master_parts_preview import evaluate, place

BACKEND = Path(__file__).resolve().parents[1]
DOCS = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted((DATA / "profiles").glob("*.json"))}
M = master()
NAME = {}
for _t in M["types"].values():
    if _t["status"] == "accepted":
        NAME.setdefault(_t["name"], _t["id"])


def run(name, **change):
    d = copy.deepcopy(DOCS[name])
    for path, value in change.items():
        target = d["profile"]; keys = path.split("__")
        for k in keys[:-1]:
            target = target.setdefault(k, {})
        target[keys[-1]] = value
    return generate(d["profile"], identity=d["identity"], evidence=d["evidence"])


def state(c, name):
    tid = NAME[name]
    return next((s, r) for s in ("included", "unknown", "excluded") for r in c[s] if r["type_id"] == tid)


@pytest.fixture(scope="module")
def catalogues():
    return {n: run(n) for n in DOCS}


# ---------------------------------------------------------------- autonomy
BLOCKED = '''
import sys, socket
BAD = {"sqlalchemy", "psycopg", "psycopg2", "alembic", "fastapi", "starlette", "httpx", "requests", "pydantic", "sqlite3", "urllib3", "aiohttp"}
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BAD or name in ("app.models", "app.database", "app.db", "app.api"):
            raise ImportError("blocked: " + name)
sys.meta_path.insert(0, Block())
def refuse(*a, **k): raise OSError("network blocked")
socket.socket = refuse; socket.create_connection = refuse; socket.getaddrinfo = refuse
'''


def isolated(code, *args):
    env = {k: v for k, v in os.environ.items() if "DATABASE" not in k.upper()}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(BACKEND))
    return subprocess.run([sys.executable, "-c", BLOCKED + code, *map(str, args)], capture_output=True, text=True, encoding="utf-8", env=env, cwd=BACKEND)


def test_all_catalogues_are_generated_without_database_web_framework_and_network(tmp_path, catalogues):
    out = isolated('from app.services.constructive_engine import main\nfor p in sys.argv[2:]: main([p, sys.argv[1]])\n'
                   'bad = sorted(m for m in sys.modules if m.split(".")[0] in BAD or m.startswith("app.models"))\nassert not bad, bad', tmp_path, *(DATA / "profiles").glob("*.json"))
    assert out.returncode == 0, out.stderr
    for name, c in catalogues.items():
        assert json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8")) == c


def test_the_old_data_engine_core_also_runs_without_database_and_network():
    out = isolated('from app.services import data_engine, canonical_rules, canonical_terms, catalogue_positions, master_parts_reconciliation\n'
                   'c = data_engine.contract(data_engine.build_catalogue([dict(pt_id=82, name="Гальмівний диск", name_en="Brake Disc", path=["Гальма"])], [], (), {}))\nassert data_engine.validate_contract(c) == []')
    assert out.returncode == 0, out.stderr


def test_isolated_primitives_are_the_same_objects():
    source = (BACKEND / "app/services/canonical_base.py").read_text(encoding="utf-8")
    assert "app." not in source
    for name in ("catalogue_format", "aleto_import"):
        assert "from app.services.canonical_base import" in (BACKEND / f"app/services/{name}.py").read_text(encoding="utf-8")


def test_engine_reads_no_source_market_price_or_oem_data():
    for name in ("constructive_engine", "master_parts_preview"):
        code = (BACKEND / f"app/services/{name}.py").read_text(encoding="utf-8")
        assert "import re\n" not in code and "re.compile" not in code          # no name patterns at run time
    for f in DATA.glob("*.json"):
        assert '"oem"' not in f.read_text(encoding="utf-8") and '"price' not in f.read_text(encoding="utf-8")


# ---------------------------------------------------------------- determinism and integrity
def test_generation_is_deterministic_and_independent_of_key_order(catalogues):
    flip = lambda v: {k: flip(v[k]) for k in reversed(v)} if isinstance(v, dict) else [flip(x) for x in v] if isinstance(v, list) else v
    for name, d in DOCS.items():
        assert generate(flip(d["profile"]), identity=d["identity"], evidence=d["evidence"])["content_sha256"] == catalogues[name]["content_sha256"]


def test_catalogues_are_valid_and_tampering_is_detected(catalogues):
    for c in catalogues.values():
        assert validate_catalogue(c) == []
        broken = copy.deepcopy(c); broken["included"][0]["quantity"] = 99
        assert "content hash mismatch" in validate_catalogue(broken)


def test_no_duplicate_physical_places(catalogues):
    for c in catalogues.values():
        places = [(r["type_id"], p) for r in c["included"] for p in r["positions"]]
        assert len(places) == len(set(places))
        ids = [r["type_id"] for s in ("included", "unknown", "excluded") for r in c[s]]
        assert len(ids) == len(set(ids)) == len(M["rules"])


def test_every_decision_has_a_machine_readable_reason(catalogues):
    for c in catalogues.values():
        for s in ("included", "unknown", "excluded"):
            for r in c[s]:
                assert r["reason"]["code"] and r["reason"]["condition"] in M["conditions"] and r["reason"]["facts"]
        assert all(None not in [a["actual"]] for r in c["included"] for a in r["reason"]["facts"])


# ---------------------------------------------------------------- master catalogue
def test_no_record_of_the_audit_registry_is_lost():
    assert len(M["records"]) == 2515 + 68 and [t["record"] for t in M["records"]] == list(range(1, 2584))
    allowed = {"accepted", "synonym", "duplicate", "non_constructive", "review", "rejected"}
    assert all(t["status"] in allowed and t["reason"] for t in M["records"])
    for t in M["records"]:
        assert ("resolves_to" in t) == (t["status"] in ("synonym", "duplicate"))
        if "resolves_to" in t:
            assert M["types"][t["resolves_to"]]["status"] == "accepted"


def test_every_current_identifier_still_resolves():
    assert set(cr.TYPES) <= set(M["resolve"])
    assert len(M["resolve"]) == 869 + 2334 + 68
    assert all(M["resolve"][t["id"]] == t["id"] for t in M["types"].values())
    from app.services.catalogue_carpot_sections import SECTIONS
    assert {t["category"] for t in M["records"]} <= set(SECTIONS)


def test_new_identifiers_follow_the_current_scheme():
    new = [t for t in M["records"] if t["record"] > 2515]
    assert len(new) == 68
    for t in new:
        assert t["id"] == cr.type_record(t["name"], t["category"], t["subcategory"])["id"] and t["id"] not in cr.TYPES


def test_all_duplicate_candidates_and_prd_conflicts_have_a_decision():
    d = json.loads((DATA / "duplicate_decisions.json").read_text(encoding="utf-8"))
    assert len(d["pairs"]) == 212 and d["prd_conflicts"] == 39
    for p in d["pairs"]:
        assert p["reason"] and p["decision"] in ("merged_as_alias", "distinct", "deferred")
        same = M["resolve"][p["a"]["id"]] == M["resolve"][p["b"]["id"]]
        assert same == (p["decision"] == "merged_as_alias")
    assert all(v in M["types"] for v in M["prd"].values())


def test_functionally_different_parts_stay_apart():
    for a, b in (("Автоматична коробка передач", "Механічна КПП"), ("Зовнішня ручка дверей", "Внутрішня ручка дверей"), ("Двері кузова", "Двері кабіни"), ("Паливний модуль", "Паливний насос"),
                 ("Кермова тяга", "Осьовий шарнір кермової тяги"), ("Компресор кондиціонера", "Електричний компресор кондиціонера")):
        assert NAME[a] != NAME[b]


def test_outer_door_handle_keeps_the_accepted_identifier():
    assert NAME["Зовнішня ручка дверей"] == cr.PRD_TYPES[1373] == M["prd"][1373] and M["prd"][3719] == NAME["Внутрішня ручка дверей"]


def test_assemblies_link_to_accepted_types_by_identifier():
    assert len(M["assemblies"]) == 24 and sum(len(a["components"]) for a in M["assemblies"]) == 154
    for a in M["assemblies"]:
        assert a["assembly_type_ids"] and all(i in M["rules"] for i in a["assembly_type_ids"])
        for c in a["components"]:
            assert c["type_id"] in M["rules"] if c["type_id"] else c["missing"]


# ---------------------------------------------------------------- rule engine
COND = {"petrol": {"fact": "fuel", "eq": "petrol"}, "loop": {"ref": "loop"}}


@pytest.mark.parametrize("expr,profile,expected", [
    ({"fact": "fuel", "eq": "petrol"}, {"fuel": "petrol"}, True), ({"fact": "fuel", "eq": "petrol"}, {"fuel": "diesel"}, False), ({"fact": "fuel", "eq": "petrol"}, {}, None),
    ({"fact": "flags.turbo", "eq": True}, {"flags": {"turbo": False}}, False), ({"fact": "flags.turbo", "eq": True}, {"flags": {}}, None), ({"not": {"ref": "petrol"}}, {}, None), ({"not": {"ref": "petrol"}}, {"fuel": "diesel"}, True),
    ({"all": [{"ref": "petrol"}, {"fact": "year", "gte": 2000}]}, {"fuel": "diesel"}, False), ({"all": [{"ref": "petrol"}, {"fact": "year", "gte": 2000}]}, {"fuel": "petrol"}, None),
    ({"any": [{"ref": "petrol"}, {"fact": "year", "gte": 2000}]}, {"year": 2005}, True), ({"any": [{"ref": "petrol"}, {"fact": "year", "gte": 2000}]}, {"year": 1990}, None),
    ({"any": [{"ref": "petrol"}, {"fact": "year", "gte": 2000}]}, {"year": 1990, "fuel": "diesel"}, False),
    ({"axle": "driven"}, {}, None), ({"axle": "driven"}, {"axles": [{"driven": False}, {}]}, None), ({"axle": "driven"}, {"axles": [{"driven": True}, {}]}, True), ({"axle": "driven"}, {"axles": [{"driven": False}, {"driven": False}]}, False)])
def test_three_valued_logic(expr, profile, expected):
    value, atoms = evaluate(expr, profile, COND)
    assert value is expected and atoms


def test_condition_cycles_are_rejected():
    with pytest.raises(ValueError):
        evaluate({"ref": "loop"}, {}, COND)


def test_an_empty_profile_includes_nothing():
    c = generate({})
    assert not c["included"] and not c["excluded"] and len(c["unknown"]) == len(M["rules"])


def test_types_without_a_sufficient_condition_are_never_included(catalogues):
    silent = {t for t, r in M["rules"].items() if r["present"] is None}
    assert len(silent) > 1000
    for c in catalogues.values():
        assert not silent & {r["type_id"] for r in c["included"]}
        assert not {t["id"] for t in M["types"].values() if t["status"] != "accepted"} & {r["type_id"] for r in c["included"]}


def test_an_unknown_fact_moves_the_part_to_unknown_not_to_coverage(catalogues):
    assert state(catalogues["bmw-328i-f30"], "Механічна КПП")[0] == state(catalogues["bmw-328i-f30"], "Автоматична коробка передач")[0] == "unknown"
    assert "gearbox" in state(catalogues["bmw-328i-f30"], "Механічна КПП")[1]["clarify"]
    c = run("bmw-328i-f30", gearbox="manual")
    assert state(c, "Механічна КПП")[0] == "included" and state(c, "Автоматична коробка передач")[0] == "excluded"
    assert c["counts"]["included_types"] == len(c["included"]) and c["counts"]["unknown"] == len(c["unknown"])


@pytest.mark.parametrize("spec,profile,expected", [
    ({"type": "one"}, {}, (["unit:1"], [])), ({"type": "count", "fact": "counts.cylinders", "times": 2}, {"counts": {"cylinders": 3}}, ([f"unit:{i}" for i in range(1, 7)], [])), ({"type": "count", "fact": "counts.cylinders"}, {}, ([], ["counts.cylinders"])),
    ({"type": "doors", "set": "hinged"}, {"side_doors": ["FL", "FR", "SR"]}, (["door:FL", "door:FR"], [])), ({"type": "hinges"}, {"side_doors": ["FL"], "hinges_per_door": {"FL": 2}}, (["door:FL:hinge:1", "door:FL:hinge:2"], [])),
    ({"type": "axle", "feature": "wheel", "split": "wheel"}, {"axles": [{"wheel": True, "wheel_count_per_side": 1}, {"wheel": True, "wheel_count_per_side": 2}]}, (["axle:1:L:wheel:1", "axle:1:R:wheel:1", "axle:2:L:wheel:1", "axle:2:L:wheel:2", "axle:2:R:wheel:1", "axle:2:R:wheel:2"], [])),
    ({"type": "axle", "feature": "shock", "split": "side", "per_side": "shock"}, {"axles": [{"shock": True}]}, ([], ["axles.1.per_side.shock"])), (None, {}, ([], ["placement_rule"]))])
def test_placements_never_invent_a_quantity(spec, profile, expected):
    assert place(spec, profile)[:2] == expected


def test_quantity_is_empty_when_any_fact_is_missing(catalogues):
    for c in catalogues.values():
        for r in c["included"]:
            assert (r["quantity"] is None) == bool(r["position_missing"])


# ---------------------------------------------------------------- contradictory and malformed profiles
@pytest.mark.parametrize("name,change,word", [
    ("nissan-leaf-ze0", dict(fuel="petrol"), "bev_engine_fuel"), ("nissan-leaf-ze0", dict(flags__turbo=True), "bev_engine_system"), ("nissan-leaf-ze0", dict(gearbox="automatic"), "bev_gearbox"), ("diesel-manual-generic", dict(ignition="coil_on_plug"), "diesel_spark"),
    ("bmw-328i-f30", dict(flags__glow_ignition=True), "spark_glow"), ("bmw-328i-f30", dict(body="coupe"), "coupe_rear_doors"), ("bmw-328i-f30", dict(drive="fwd"), "drive contradicts"), ("bmw-328i-f30", dict(gearbox="ecvt"), "ecvt_not_hybrid"), ("bmw-328i-f30", dict(flags__transfer_case=True), "transfer_without_awd"),
    ("volvo-xc90-ii-t6-awd", dict(drive="rwd"), "drive contradicts"), ("daf-xf105-460-ft", dict(kind="passenger"), "tractor_passenger"), ("bmw-328i-f30", dict(flags__magic=True), "unknown fact flags.magic"), ("bmw-328i-f30", dict(colour="red"), "unknown fact colour"), ("bmw-328i-f30", dict(gearbox="робот"), "not allowed"),
    ("bmw-328i-f30", dict(counts__cylinders=-1), "counts.cylinders"), ("bmw-328i-f30", dict(flags__turbo="yes"), "flags.turbo"), ("bmw-328i-f30", dict(side_doors=["FL", "FL"]), "side_doors"), ("bmw-328i-f30", dict(door_features__door_glass=["SL"]), "outside side_doors")])
def test_contradictions_and_unknown_facts_are_rejected(name, change, word):
    with pytest.raises(ProfileError, match=word):
        run(name, **change)


def test_contradictory_axles_are_rejected():
    for extra in (dict(drum_brakes=True), dict(air_suspension=True), dict(rigid_beam=True), dict(halfshaft=True, driven=False)):
        p = copy.deepcopy(DOCS["bmw-328i-f30"]["profile"]); p["axles"][0].update(extra)
        with pytest.raises(ProfileError):
            validate(p)


def test_every_profile_fact_needs_evidence():
    d = DOCS["bmw-328i-f30"]
    with pytest.raises(ProfileError, match="fact without evidence"):
        validate(d["profile"], {k: v for k, v in d["evidence"].items() if k != "*"})


# ---------------------------------------------------------------- vehicles
def test_daf_gets_truck_parts_and_no_passenger_replacements(catalogues):
    c = catalogues["daf-xf105-460-ft"]
    for name, n in (("Бампер", 1), ("Скло дверей", 2), ("Замок дверей", 2), ("Зовнішня ручка дверей", 2), ("Внутрішня ручка дверей", 2), ("Склопідіймач", 2), ("Двері кабіни", 2), ("Дзеркало кабіни", 2), ("Шина", 6), ("Колісний диск", 6), ("Поршень", 6), ("Сідельно-зчіпний пристрій", 1), ("Акумулятор низьковольтний", 2)):
        assert (state(c, name)[0], state(c, name)[1]["quantity"]) == ("included", n), name
    for name, by in (("Двері кузова", "Двері кабіни"), ("Бокове дзеркало", "Дзеркало кабіни")):
        s, r = state(c, name); assert s == "excluded" and r["reason"]["code"] == "replaced_by_type" and r["reason"]["replaced_by"] == NAME[by]
    for name in ("Свічка запалювання", "Котушка запалювання", "Головний гальмівний циліндр", "Вакуумний підсилювач гальм", "Тягова батарея", "Привід колеса", "Ланцюг ГРМ", "Ремінь ГРМ"):
        assert state(c, name)[0] == "excluded", name
    for name in ("Гальмівний диск", "Гальмівний барабан", "Механічна КПП", "Листова ресора", "Осушувач кондиціонера"):
        assert state(c, name)[0] == "unknown", name
    assert state(c, "Крило кузова")[1]["quantity"] is None            # fenders exist, their number is not stated


def test_hybrid_and_electric_vehicles(catalogues):
    p, l = catalogues["toyota-prius-nhw20"], catalogues["nissan-leaf-ze0"]
    for name in ("Гібридна трансмісія (трансаксл) у зборі", "Тягова батарея", "Тяговий інвертор", "Електричний компресор кондиціонера", "Педаль стоянкового гальма", "Гальмівний барабан", "Ланцюг ГРМ", "Свічка запалювання"):
        assert state(p, name)[0] == "included", name
    for name in ("Стартер", "Генератор", "Компресор кондиціонера", "Механічна КПП", "Автоматична коробка передач", "Вакуумний підсилювач гальм", "Турбокомпресор", "Бортовий зарядний пристрій"):
        assert state(p, name)[0] == "excluded", name
    assert state(p, "Тяговий електродвигун")[1]["quantity"] == 2
    assert not [r["name_uk"] for r in l["included"] if r["category"] == "Двигун та його системи" and r["reason"]["condition"] in ("engine", "poppet_engine", "spark", "injection", "fuel_tank")]
    for name in ("Двигун у зборі", "Паливний бак", "Масляний фільтр", "Вихлопна труба", "Термостат", "Стартер"):
        assert state(l, name)[0] == "excluded", name
    for name in ("Бортовий зарядний пристрій", "Роз’єм заряджання", "Радіатор охолодження", "Педаль акселератора"):
        assert state(l, name)[0] == "included", name


def test_diesel_with_manual_gearbox(catalogues):
    c = catalogues["diesel-manual-generic"]
    for name, n in (("Механічна КПП", 1), ("Свічка розжарювання", 4), ("Головний циліндр зчеплення", 1), ("Педаль зчеплення", 1), ("Паливна форсунка", 4)):
        assert (state(c, name)[0], state(c, name)[1]["quantity"]) == ("included", n), name
    assert state(c, "Гідротрансформатор")[0] == state(c, "Свічка запалювання")[0] == "excluded" and state(c, "Ремінь ГРМ")[0] == state(c, "Сажовий фільтр")[0] == "unknown"


def test_xc90_options_stay_undetermined(catalogues):
    c = catalogues["volvo-xc90-ii-t6-awd"]
    for name in ("Пневмоподушка підвіски", "Пружина підвіски", "Листова ресора", "Люк даху", "Камера заднього огляду", "Фаркоп"):
        assert state(c, name)[0] == "unknown", name
    assert state(c, "Клапан фазорегулятора випуску")[0] == "unknown" and state(c, "Роздавальна коробка")[0] == "included" and state(c, "Ланцюг ГРМ")[0] == "excluded"


def test_components_of_an_included_assembly_are_linked(catalogues):
    a = next(x for x in catalogues["bmw-328i-f30"]["assemblies"] if x["id"] == "doors")
    assert a["assembly_type_ids"] == [NAME["Двері кузова"]] and {c["state"] for c in a["components"]} >= {"included", "unknown"}
    assert any(c["state"] == "no_type" and c["type_id"] is None for x in catalogues["bmw-328i-f30"]["assemblies"] for c in x["components"])


# ---------------------------------------------------------------- sources are additive
def test_sources_confirm_and_add_but_never_remove(catalogues):
    d = DOCS["bmw-328i-f30"]; base = catalogues["bmw-328i-f30"]; mt, disc = (next(k for k, v in M["prd"].items() if v == NAME[n]) for n in ("Механічна КПП", "Гальмівний диск"))
    ev = [dict(source="oracle", source_id=x) for x in (disc, mt, 999999999)] + [dict(source="oracle", type_id=NAME["Гальмівний барабан"])]
    c = generate(d["profile"], identity=d["identity"], evidence=d["evidence"], source_evidence=ev)
    assert {r["type_id"] for r in base["included"]} <= {r["type_id"] for r in c["included"]} and validate_catalogue(c) == []
    assert state(c, "Гальмівний диск")[1]["state"] == "confirmed" and state(c, "Механічна КПП")[1]["reason"]["code"] == "added_by_source" and state(c, "Механічна КПП")[1]["quantity"] is None
    assert state(c, "Гальмівний барабан")[0] == "excluded" and {w["code"] for w in c["warnings"]} >= {"source_conflicts_with_profile", "source_without_accepted_type"}
    assert c["counts"]["included_by_source_only"] == 1 and c["counts"]["included_on_documented_facts"] == base["counts"]["included_on_documented_facts"]
    assert c["counts"]["confirmed_by_source"] == 2 and base["counts"]["confirmed_by_source"] == 0


# ---------------------------------------------------------------- old algorithm, contract, CLI
EXPECTED_LOST = {"alternator_clutch", "exhaust_manifold", "fuel_filter", "water_pump", "booster", "at_filter", "at_pan", "cam_sensor", "engine_ecu"}

# The old algorithm placed a belt compressor, a vacuum booster and an engine thermostat on vehicles that have none.
EXCLUDED_NOW = {("nissan-leaf-ze0", "thermostat"), ("nissan-leaf-ze0", "booster"), ("nissan-leaf-ze0", "ac_compressor"), ("toyota-prius-nhw20", "booster"), ("toyota-prius-nhw20", "ac_compressor")}


@pytest.mark.parametrize("name", list(DOCS))
def test_differences_from_the_old_algorithm_are_only_the_reviewed_ones(name):
    rows, _, _ = compare(DOCS[name]["profile"])
    assert len(rows) == len({r["key"] for r in rows}) > 150
    for r in rows:
        if r["change"] == "presence_no_longer_assumed":
            assert r["key"] in EXPECTED_LOST, r
        if r["change"] == "positions_changed":
            assert r["key"] in ("wiper_motor", "battery"), r
        if r["change"] == "excluded_now":
            assert r["old_state"] == "review" or (name, r["key"]) in EXCLUDED_NOW, r
        if r["change"] == "quantity_no_longer_assumed":
            assert r["old_positions"] == ["unit:1"], r     # only the former "single" assumption disappears


def test_contract_preview_is_valid_and_claims_no_source(catalogues):
    for c in catalogues.values():
        payload = to_contract_v1(c)
        assert validate_contract(payload) == [] and len(payload["types"]) == len(c["included"])
        assert not any(t["sources"] or t["oem"] or any(p["oem"] for p in t["positions"]) for t in payload["types"])


def test_cli(tmp_path, capsys, catalogues):
    assert main([str(DATA / "profiles/bmw-328i-f30.json"), str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["content_sha256"] == catalogues["bmw-328i-f30"]["content_sha256"]
    assert (tmp_path / "bmw-328i-f30.csv").read_text(encoding="utf-8-sig").count("\n") == len(M["rules"]) + 1
