"""Data Engine: sources -> one Master Catalogue contract. Real rules and real fixtures, no mocks."""
import os
import subprocess
import sys
import csv
import io
import json
import re
from copy import deepcopy
from pathlib import Path

import pytest

from app.services import aleto_evidence, aleto_import
from app.services import data_engine as de
from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, TYPES, classify
from app.services.catalogue_carpot_sections import SECTIONS
from app.services.plan_parts_catalogue import CURATED, KIND_CODES, SUBS

FIXTURE = Path(__file__).parent / "fixtures" / "plan_parts_categories_volvo_9743_632.json"
RESULTS = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]["results"]
CONTROL = json.loads((FIXTURE.parent / "plan_parts_categories_xc90_107555.json").read_text(encoding="utf-8"))["data"]["results"]
ORACLE = json.loads((FIXTURE.parent / "oracle_types_xc90_107555.json").read_text(encoding="utf-8"))["oracle"]
PROFILE = dict(fuel="petrol", drive="awd")


def build(profile=None, aleto=(), oracle=None):
    return de.build_catalogue(RESULTS, oracle, aleto, profile)


def test_curated_catalogue_is_well_formed():
    assert len(CURATED) >= 632
    finer = 0
    for sid, row in CURATED.items():
        assert row["section"] in SECTIONS and row["subcategory"], sid
        finer += row["subcategory"] not in SUBS[SECTIONS.index(row["section"])]  # reviewed Oracle-navigation subcategories
        assert row["kind"] in KIND_CODES.values(), sid
        assert row["uk"], f"{sid} {row['en']} has no Ukrainian name"
    assert finer <= 12


def test_every_source_type_is_accounted_for_and_nothing_is_lost():
    cat = build(dict(fuel="petrol", drive="awd"))
    ids = {r["source_id"] for bucket in ("included", "excluded", "unresolved") for r in cat[bucket]}
    sources = {r["pt_id"] for r in RESULTS} | {int(k) for k in json.loads(
        (Path(de.__file__).parents[1] / "data" / "xc90_107555_navigation.json").read_text(encoding="utf-8"))}
    assert ids == sources
    s = cat["stats"]
    assert s["included"] + s["excluded"] + s["unresolved"] == s["source_types"] == len(sources)
    assert s["unresolved"] == 0 and s["categories"] == 12


def test_plan_parts_and_oracle_share_one_identity_per_function():
    cat = build()
    both = [r for r in cat["included"] if r["sources"] == ["oracle", "plan.parts"]]
    assert len(both) >= 100
    for row in cat["included"]:
        assert row["canonical_type_id"] in TYPES
        assert row["identity"] in ("master_seed", "catalogue_vocabulary", "canonical_rules", "existing_type_by_name")
    # the same source id always resolves to the same canonical type, whichever source names it
    plan_only = de.build_catalogue(RESULTS, [], ())
    oracle_only = de.build_catalogue([], None, ())
    by_plan = {r["source_id"]: r["canonical_type_id"] for r in plan_only["included"]}
    by_oracle = {r["source_id"]: r["canonical_type_id"] for r in oracle_only["included"]}
    shared = set(by_plan) & set(by_oracle)
    assert len(shared) >= 100 and all(by_plan[i] == by_oracle[i] for i in shared)


def test_catalogue_vocabulary_extends_the_classifier_without_new_identity_space():
    assert CATALOGUE_TYPES and all(tid in TYPES for tid in CATALOGUE_TYPES.values())
    for prd, tid in PRD_TYPES.items():
        assert tid in TYPES
        if prd in CATALOGUE_TYPES:
            assert CATALOGUE_TYPES[prd] == tid or CATALOGUE_TYPES[prd] in TYPES
    # an exact curated Ukrainian name resolves to its own type in the shared classifier
    row = CURATED[4400]
    assert row["uk"] == "Шина"
    result = classify(dict(title="Шина", category="Підвіска та ходова частина", subcategory="Колеса та шини", key="k", sha="s"))
    assert result["type_id"] == CATALOGUE_TYPES[4400]


def test_control_vehicle_catalogue_reproduces_the_source_counts():
    cat = de.build_catalogue(CONTROL, ORACLE, (), PROFILE)
    s = cat["stats"]
    assert s["by_sources"] == {"oracle+plan.parts": 108, "oracle": 5, "plan.parts": 337} and s["source_types"] == 450
    assert (s["included"], s["excluded"], s["unresolved"]) == (412, 38, 0) and s["categories"] == 12
    assert s["oem"]["distinct_raw_values"] == 372 and s["oem"]["by_source"] == {"oracle": 334}
    assert len([r for r in ORACLE if r["oem"]]) == 80
    assert s["oem"]["types_with_oem"] >= 77  # 80 source types; duplicates of one function merge
    assert "Oracle" in {r["sources"][0].title() for r in cat["included"]}


def test_no_source_id_and_no_oem_value_is_lost():
    cat = de.build_catalogue(CONTROL, ORACLE, (), PROFILE)
    proof = de.verify_no_loss(CONTROL, ORACLE, cat)
    assert proof["ok"] and proof["source_ids"] == proof["placed_ids"] == 450
    assert proof["source_oem_values"] == proof["kept_oem_values"] == 372
    gone = deepcopy(cat)
    gone["included"] = gone["included"][1:]
    assert not de.verify_no_loss(CONTROL, ORACLE, gone)["ok"]


def test_tools_fluids_accessories_and_services_are_excluded_with_reasons():
    cat = de.build_catalogue(CONTROL, ORACLE, (), PROFILE)
    reasons = {r["name_en"]: r["reason"] for r in cat["excluded"]}
    assert reasons["Antifreeze"] == "consumable_or_fluid"
    assert reasons["Oil Filter Wrench"] == "workshop_tool"
    assert reasons["Tuning Module, engine performance increase"] == "irrelevant_accessory"
    assert reasons["Soot/Particulate Filter Cleaning"] == "service"
    included = {r["name_en"] for r in cat["included"]}
    assert not included & set(reasons)
    assert all(r["reason_uk"] for r in cat["excluded"])


def test_vehicle_profile_decides_diesel_and_awd_parts_without_inventing_fitment():
    petrol = {r["name_en"] for r in build(dict(fuel="petrol", drive="awd"))["excluded"] if r["reason"] == "incompatible_with_vehicle"}
    assert {"Glow Plug", "Injection Pump", "Soot/Particulate Filter, exhaust system"} <= petrol
    assert "Transfer Case Oil" not in petrol
    # AC expansion valve nozzle and a parking heater plug do not presuppose a diesel engine
    assert "Injector Nozzle, expansion valve" not in petrol and "Glow Plug, parking heater" not in petrol
    diesel = build(dict(fuel="diesel", drive="awd"))
    assert not [r for r in diesel["excluded"] if r["reason"] == "incompatible_with_vehicle"]
    unknown = build({})
    glow = next(r for r in unknown["included"] if r["name_en"] == "Glow Plug")
    assert glow["unverified"] and "fuel" in glow["applicability"]
    fwd = {r["name_en"] for r in build(dict(fuel="petrol", drive="fwd"))["excluded"] if r["reason"] == "incompatible_with_vehicle"}
    assert "Actuator, transfer case" in fwd


def test_physical_position_comes_only_from_the_name():
    cat = build()
    rows = {r["name_en"]: r for r in cat["included"]}
    assert rows["Rear Muffler"]["position"] == "rear" and rows["Front Muffler"]["position"] == "front"
    assert rows["Rear Muffler"]["canonical_type_id"] == rows["Front Muffler"]["canonical_type_id"]
    assert "duplicate_of" not in rows["Rear Muffler"] and "duplicate_of" not in rows["Front Muffler"]
    assert rows["Brake Caliper"]["placement_status"] == "not_specified" and rows["Brake Caliper"]["position"] == "unknown"


def test_oem_is_attached_only_to_the_exact_type_and_with_its_source():
    base = build()
    target = next(r for r in base["included"] if r["name_en"] == "Brake Disc")
    other = next(r for r in base["included"] if r["name_en"] == "Brake Caliper")
    evidence = [dict(type_id=target["canonical_type_id"], oem="31471034", article="ATE 24.0125", brand="ATE"),
                dict(type_id="not-a-known-type", oem="99999999")]
    cat = build(aleto=evidence)
    disc = next(r for r in cat["included"] if r["name_en"] == "Brake Disc")
    caliper = next(r for r in cat["included"] if r["name_en"] == "Brake Caliper")
    assert [(o["code"], o["source"], o["status"]) for o in disc["oem"]] == [("31471034", "aleto", "generation_candidate")]
    assert caliper["oem"] == other["oem"]
    assert "99999999" not in json.dumps(cat["included"])
    assert cat["stats"]["oem"]["types_with_oem"] == base["stats"]["oem"]["types_with_oem"] + 1


def test_oracle_oem_keeps_its_provenance_and_missing_oem_does_not_block():
    oracle = [dict(prd=78, name_source="Brake Caliper", name_uk="Гальмівний супорт",
                   category_path=["Гальмівна система", "Гальмівні супорти", "Супорт"], kind="part", oem=["31262129", "31262129", " "])]
    cat = de.build_catalogue([], oracle, ())
    row = cat["included"][0]
    assert [(o["code"], o["raw"], o["status"]) for o in row["oem"]] == [("31262129", ["31262129"], "source_linked")]
    bare = de.build_catalogue(RESULTS, None, ())
    assert bare["stats"]["included"] > 500 and bare["stats"]["oem"]["types_with_oem"] == 0


def test_build_is_idempotent_and_the_contract_hash_is_stable():
    first, second = de.contract(build(dict(fuel="petrol", drive="awd"))), de.contract(build(dict(fuel="petrol", drive="awd")))
    assert first == second and first["content_sha256"] == second["content_sha256"]
    assert de.validate_contract(first) == []
    assert de.contract(build(dict(fuel="diesel", drive="awd")))["content_sha256"] != first["content_sha256"]


def test_contract_rejects_tampering_unknown_version_and_bad_oem():
    payload = de.contract(build())
    bad = deepcopy(payload)
    bad["types"][0]["name_uk"] = "Підмінена назва"
    assert "content hash mismatch" in de.validate_contract(bad)
    bad = deepcopy(payload)
    bad["contract"] = "carpot.catalogue.contract.v0"
    assert "unsupported contract version" in de.validate_contract(bad)
    bad = deepcopy(payload)
    bad["types"][0]["oem"] = [dict(code="", source="somewhere")]
    errors = de.validate_contract(bad)
    assert any(e.startswith("invalid OEM") for e in errors) and "content hash mismatch" in errors


def test_exports_have_the_required_columns_and_every_decision_is_listed():
    cat = build(dict(fuel="petrol", drive="awd"))
    rows = list(csv.reader(io.StringIO(de.to_csv(cat))))
    assert rows[0][:7] == ["Категорія", "Підкатегорія", "Запчастина", "Фізичне розташування", "OEM", "Джерело", "Статус застосовності"]
    assert len(rows) - 1 == cat["stats"]["included_primary"]
    status = {r[6] for r in rows[1:]}
    assert "Лише Plan.parts, потребує підтвердження" in status
    skipped = list(csv.reader(io.StringIO(de.excluded_csv(cat))))
    assert len(skipped) - 1 == cat["stats"]["excluded"] + cat["stats"]["unresolved"] + cat["stats"]["duplicates"]
    assert all(row[4] for row in skipped[1:])


def n(raw):
    return de.normalize_oem(raw)


def test_oem_normalisation_keeps_the_original_and_separates_markers():
    assert n("31 370 089")["code"] == "31370089"
    assert n("31370089-0") == dict(raw="31370089-0", code="31370089", qty=None, suffix="-0", flags=["suffix_separated"])
    pack = n("31 375 696 (16X)")
    assert (pack["code"], pack["qty"], pack["raw"]) == ("31375696", 16, "31 375 696 (16X)")
    assert (n("9186135 S1")["code"], n("9186135 S1")["suffix"]) == ("9186135", "S1")
    assert (n("31407748 (C)")["code"], n("31407748 (C)")["suffix"]) == ("31407748", "C")
    assert n("00000000031329981")["code"] == "31329981" and "zero_padding_removed" in n("00000000031329981")["flags"]
    assert n("3 144 562 1")["code"] == n("3144562-1")["code"] == n("31445621")["code"] == "31445621"
    assert n("1 161 231-4")["code"] == "11612314" and n("306 397 80")["code"] == "30639780" and n("3135 2922")["code"] == "31352922"
    assert "non_numeric" in n("FBOE7")["flags"] and n("FBOE7")["code"] == "FBOE7"
    assert "empty" in n("  ")["flags"] and n(None)["code"] == ""


def test_oem_spellings_of_one_number_collapse_but_stay_traceable():
    entries = de.collect_oem(["31 370 089", "31370089", "31370089-0"], "oracle", "source_catalogue", 8)
    assert len(entries) == 1
    assert entries[0]["raw"] == ["31 370 089", "31370089", "31370089-0"] and entries[0]["suffixes"] == ["-0"]


def test_same_oem_on_different_functions_is_a_conflict_never_copied():
    oracle = [dict(prd=322, name_source="x", category_path=["a"], kind="part", oem=["31 375 696"]),
              dict(prd=323, name_source="x", category_path=["a"], kind="part", oem=["31 375 696 (16X)"])]
    cat = de.build_catalogue([], oracle, ())
    rows = {r["source_id"]: r for r in cat["included"]}
    assert rows[322]["canonical_type_id"] != rows[323]["canonical_type_id"]
    for r in rows.values():
        assert [(e["code"], e["status"]) for e in r["oem"]] == [("31375696", "cross_type_conflict")]
    assert cat["stats"]["oem"]["cross_type_conflicts"] == ["31375696"]
    assert cat["stats"]["oem"]["types_with_confirmed_oem"] == 0


def test_duplicate_source_ids_merge_their_oem_into_one_type():
    oracle = [dict(prd=i, name_source="Датчик, температура охлаждающей жидкости", category_path=["x"], kind="part", oem=oem)
              for i, oem in ((830, ["3 064 671 3", "30646713"]), (2055, ["30646713", "31339941"]))]
    cat = de.build_catalogue([], oracle, ())
    assert cat["stats"]["duplicates"] == 1
    merged = next(r for r in cat["included"] if "duplicate_of" not in r)
    assert [e["code"] for e in merged["oem"]] == ["30646713", "31339941"]
    assert merged["merged_source_ids"] == [2055] and merged["oem"][0]["source_ids"] == [830, 2055]


def test_oem_report_lists_every_original_value():
    cat = build(oracle=[dict(prd=7, name_source="Масляный фильтр", category_path=["Смазывание"], kind="part",
                             oem=["31372212", "31372212-0", "31372214"])])
    report = list(csv.reader(io.StringIO(de.oem_csv(cat))))
    assert [r[2] for r in report[1:]] == ["31372212", "31372214"] and "31372212 | 31372212-0" in report[1][3]


def test_unknown_names_are_kept_as_unresolved_never_guessed():
    cat = de.build_catalogue([dict(pt_id=999001, name="Zorblax Widget, experimental", article_count=1)], [], ())
    assert cat["included"] == [] and cat["excluded"] == []
    assert [(r["source_id"], r["reason"]) for r in cat["unresolved"]] == [(999001, "needs_translation")]
    assert cat["unresolved"][0]["name_en"] == "Zorblax Widget, experimental"


def test_adapters_reject_malformed_source_rows_without_failing():
    assert de.plan_parts_adapter([dict(pt_id="7", name="x"), dict(pt_id=0, name="x"), dict(pt_id=5, name=" ")]) == []
    assert de.oracle_adapter([dict(prd="1"), dict(prd=-1), {}]) == []
    assert de.aleto_adapter([dict(type_id="t"), dict(oem="1")]) == []


def test_no_make_specific_rules_in_the_engine():
    source = Path(de.__file__).read_text(encoding="utf-8").casefold()
    for brand in ("volvo", "bmw", "toyota", "renault", "daf", "audi", "skoda", "mercedes"):
        assert not re.search(r"\b" + brand + r"\b", source)


# ---------------------------------------------------------------- acceptance package: real Aleto data, positions, applicability

XC90 = dict(PROFILE, ktype=107555, engine_labels=["t6"], construction_reference="volvo-xc90-ii-2016-construction")


@pytest.fixture(scope="module")
def enriched():
    base = de.build_catalogue(CONTROL, ORACLE, (), XC90)
    offers = aleto_evidence.package_offers(aleto_import.load_package(aleto_import.BUNDLED_PACKAGE), "Volvo XC90")
    rows, decisions = aleto_evidence.collect(offers, de.types_by_source_id(base), XC90, manufacturer="Volvo", model="XC90",
                                             rows=[r for r in base["included"] if "duplicate_of" not in r])
    return base, offers, rows, decisions, de.build_catalogue(CONTROL, ORACLE, rows, XC90)


def by_id(cat):
    return {r["source_id"]: r for r in cat["included"] if "duplicate_of" not in r}


def test_wheel_stud_and_wheel_bolt_are_two_types_with_marked_conflicts():
    rows = by_id(de.build_catalogue(CONTROL, ORACLE, (), PROFILE))
    stud, bolt = rows[657], rows[2070]
    assert (stud["name_uk"], bolt["name_uk"]) == ("Колісна шпилька", "Колісний болт")
    assert stud["canonical_type_id"] != bolt["canonical_type_id"]
    shared = {e["code"] for e in stud["oem"]} & {e["code"] for e in bolt["oem"]}
    assert shared and all(e["status"] == "cross_type_conflict" for r in (stud, bolt) for e in r["oem"] if e["code"] in shared)


def test_real_aleto_package_enriches_oem_without_changing_types_or_losing_data(enriched):
    base, offers, rows, decisions, cat = enriched
    before, after = base["stats"], cat["stats"]
    assert after["oem"]["types_with_oem"] >= before["oem"]["types_with_oem"] + 50
    for key in ("source_types", "included", "excluded", "unresolved", "canonical_types", "categories", "subcategories"):
        assert before[key] == after[key]
    assert de.verify_no_loss(CONTROL, ORACLE, cat, rows)["ok"]
    assert len(decisions) == len(offers) and all(d["outcome"] for d in decisions)
    assert sum(d["outcome"] == "used" for d in decisions) == len(rows)
    old = by_id(base)
    for sid, r in by_id(cat).items():  # Oracle evidence is never replaced or removed
        assert {(e["code"], x) for e in old[sid]["oem"] for x in e["raw"]} <= {(e["code"], x) for e in r["oem"] for x in e["raw"]}
        assert all(e["fitment"] == ("modification" if e["source"] == "oracle" else "generation") for e in r["oem"])
        assert all(e["status"] != "source_linked" for e in r["oem"] if e["fitment"] == "generation")
        assert r["unverified"] == old[sid]["unverified"]
    assert after["oem"]["types_with_confirmed_oem"] <= before["oem"]["types_with_confirmed_oem"]
    promoted = deepcopy(de.contract(cat))
    next(e for t in promoted["types"] for e in t["oem"] if e["status"] == "generation_candidate")["status"] = "source_linked"
    assert any(x.startswith("invalid OEM") for x in de.validate_contract(promoted))
    assert de.validate_contract(de.contract(cat)) == []
    assert not re.search(r'"(price|currency|cost)', json.dumps(de.contract(cat)))


def offer(title, oem="31400000", condition="Б/У"):
    return dict(article="1", title=title, oem=oem, condition=condition, paths=[("Гальмівна система", "Супорти")])


@pytest.mark.parametrize("title,extra,outcome", [
    ("Супорт передній лівий Volvo XC90 16-26", {}, "used"),
    ("Супорт передній лівий Volvo XC90 16-26", dict(condition="Новий аналог"), "aftermarket_analogue"),
    ("Супорт передній лівий Volvo XC90 16-26", dict(oem=""), "no_oem"),
    ("Супорт передній лівий Volvo XC90 16-26 T8", {}, "other_engine"),
    ("Мотор супорта задній лівий Volvo XC90 16-26", {}, "used"),
    ("Кронштейн супорта Volvo XC90 16-26", {}, "function_not_recognised"),
    ("Чверть передня ліва Volvo XC90 16-23", {}, "other_place_than_type"),
    ("Крило заднє праве Volvo XC90 16-23", {}, "other_place_than_type"),
])
def test_every_offer_gets_one_explicit_decision(enriched, title, extra, outcome):
    base = enriched[0]
    rows, decisions = aleto_evidence.collect([offer(title, **extra)], de.types_by_source_id(base), XC90, manufacturer="Volvo",
                                             model="XC90", rows=[r for r in base["included"] if "duplicate_of" not in r])
    assert [d["outcome"] for d in decisions] == [outcome] and len(rows) == (outcome == "used")


def test_reviewed_title_beginnings_point_to_existing_catalogue_types():
    known = set(CURATED) | {r["pt_id"] for r in CONTROL}
    assert {sid for sid, _ in aleto_evidence.ALIASES.values()} <= known
    assert aleto_evidence.head_source_id("кронштейн супорта") is None
    assert aleto_evidence.head_source_id("поршень супорта") == 2248 and aleto_evidence.head_source_id("поршень") == 443


def test_positions_come_from_master_names_and_titles_only(enriched):
    rows = by_id(enriched[4])
    places = lambda sid: {(p["position"], p["side"]) for p in rows[sid]["positions"]}
    corners = {(a, s) for a in ("front", "rear") for s in ("left", "right")}
    assert places(78) == corners and rows[78]["quantity"] == 4
    assert places(259) == {("front", "left"), ("front", "right")} and places(290) == {("rear", "left"), ("rear", "right")}
    # "rear view" and "reverse gear" are functions, not the rear axle
    assert places(50) == {("unknown", "left"), ("unknown", "right")}
    assert rows[807]["placement_status"] == "not_specified"
    # no Master scheme or an incomplete one: the quantity stays unknown, pack marks are not a quantity
    assert all(r["quantity"] is None for r in rows.values() if r["position_missing"])
    assert rows[322]["quantity"] is None
    assert all(p["evidence"] for r in rows.values() for p in r["positions"])
    without = de.build_catalogue(CONTROL, ORACLE, (), PROFILE)
    assert {e for r in without["included"] if "duplicate_of" not in r for p in r["positions"] for e in p["evidence"]} <= {"source_name"}


def test_modification_and_vin_equipment_are_separate_and_missing_oem_never_blocks(enriched):
    rows = by_id(enriched[4])
    plan_only = [r for r in rows.values() if r["sources"] == ["plan.parts"]]
    assert len(plan_only) == 301
    status = {r["applicability_detail"]["modification"]["status"] for r in plan_only}
    assert status == {"linked_single_source", "linked_with_market_evidence", "needs_vehicle_attribute"}
    for r in rows.values():
        detail = r["applicability_detail"]
        assert detail["vin_configuration"]["status"] == "not_verified" and detail["blocks_receiving"] is False
    assert [r["source_id"] for r in plan_only if r["attribute_conflicts"]] == [12, 70, 205, 249, 3990, 4401, 8313]
    assert rows[188]["applicability_detail"]["vin_configuration"]["reasons"] == ["equipment:suspension_type"]
    assert any(not r["oem"] for r in plan_only)


def test_command_line_run_is_utf8_whatever_the_system_encoding(tmp_path):
    source = tmp_path / "inputs.json"
    source.write_text(json.dumps(dict(plan_parts=CONTROL, oracle=ORACLE, profile=XC90), ensure_ascii=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    run = subprocess.run([sys.executable, "-m", "app.services.data_engine", str(source), str(tmp_path / "out")],
                         cwd=Path(de.__file__).parents[2], env=dict(env, PYTHONUTF8="0", LC_ALL="C", PYTHONCOERCECLOCALE="0"), capture_output=True)
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")
    payload = json.loads((tmp_path / "out" / "catalogue.json").read_text(encoding="utf-8"))
    assert de.validate_contract(payload) == [] and any(t["name_uk"] == "Колісна шпилька" for t in payload["types"])


# ---------------------------------------------------------------- functions the sources do not list (bounded package)

CONTROL_VEHICLE = dict(XC90, year=2016, transmission="automatic", mixture="direct_injection", brakes="disc", steering="electric")


@pytest.fixture(scope="module")
def widened(enriched):
    names = dict(manufacturer="Volvo", model="XC90")
    base = de.build_catalogue(CONTROL, ORACLE, (), CONTROL_VEHICLE)
    additions, report = aleto_evidence.select_additions(enriched[1], de.types_by_source_id(base), CONTROL_VEHICLE, **names)
    wider = de.build_catalogue(CONTROL, ORACLE, (), CONTROL_VEHICLE, additions)
    rows, decisions = aleto_evidence.collect(enriched[1], de.types_by_source_id(base), CONTROL_VEHICLE, **names,
                                             rows=[r for r in wider["included"] if "duplicate_of" not in r])
    return base, additions, report, rows, decisions, de.build_catalogue(CONTROL, ORACLE, rows, CONTROL_VEHICLE, additions)


def test_parts_that_contradict_the_control_vehicle_are_excluded_only_with_a_proven_attribute():
    incompatible = lambda cat: {r["source_id"] for r in cat["excluded"] if r["reason"] == "incompatible_with_vehicle"}
    extra = incompatible(de.build_catalogue(CONTROL, ORACLE, (), CONTROL_VEHICLE)) - incompatible(de.build_catalogue(CONTROL, ORACLE, (), PROFILE))
    assert extra == {12, 70, 205, 249, 3990, 4401, 8313}


def test_outside_types_join_only_as_existing_unverified_master_types(widened):
    base, additions, report, rows, _, cat = widened
    assert len(additions) >= 20 and all(a["canonical_type_id"] in TYPES for a in additions)
    present = {r["canonical_type_id"] for r in base["included"]}
    assert not present & {a["canonical_type_id"] for a in additions}
    primary = [r for r in cat["included"] if "duplicate_of" not in r]
    assert len({r["canonical_type_id"] for r in primary}) == len(primary)
    names = [r["name_uk"] for r in primary]
    assert len(set(names)) == len(names)
    for r in primary:
        if r["sources"] == ["aleto"]:
            assert r["unverified"] and r["applicability_detail"]["modification"]["status"] == "unknown"
            assert r["oem"] and all(e["status"] != "source_linked" and e["fitment"] == "generation" for e in r["oem"])
    by_decision = {x["name_uk"]: x["decision"] for x in report}
    assert by_decision["Скло дверей"] == by_decision["Накладка бампера"] == "same_as" and by_decision["Підкермовий перемикач"] == "hold"
    assert all(x["proving_offers"] >= aleto_evidence.MIN_OFFERS for x in report if x["decision"] == "add")
    assert {x["decision"] for x in report if x["note"] == "not reviewed"} <= {"hold"}  # unreviewed functions never join
    assert de.verify_no_loss(CONTROL, ORACLE, cat, rows)["ok"] and de.validate_contract(de.contract(cat)) == []
    with pytest.raises(ValueError):
        de.build_catalogue(CONTROL, ORACLE, (), CONTROL_VEHICLE, [*additions, additions[0]])


def test_outside_type_needs_independent_offers_for_this_vehicle(widened):
    known = de.types_by_source_id(widened[0])

    def decide(*titles, **extra):
        offers = [dict(offer(t, **extra), article=str(i), paths=[("Підвіска", "Стабілізатор")]) for i, t in enumerate(titles)]
        return [r["decision"] for r in aleto_evidence.select_additions(offers, known, CONTROL_VEHICLE, manufacturer="Volvo", model="XC90")[1]]

    good = "Стабілізатор передній Volvo XC90 16-26"
    assert decide(good, good) == ["add"]
    assert decide(good) == ["insufficient_evidence"]
    for other in ("Стабілізатор передній Volvo XC90 19-26", "Стабілізатор передній Volvo XC60 16-26", "Стабілізатор передній Volvo XC90 16-26 T8"):
        assert decide(good, other) == ["insufficient_evidence"]
    assert decide(good, good, condition="Новий аналог") == decide(good, good, oem="") == ["insufficient_evidence"]
    # The vehicle card names the generation ("XC90 II (256)"); titles name the model line, years tell generations apart.
    offers = [dict(offer(good), article=str(i), paths=[("Підвіска", "Стабілізатор")]) for i in range(2)]
    generation = aleto_evidence.select_additions(offers, known, CONTROL_VEHICLE, manufacturer="Volvo", model="XC90 II (256)")
    assert [r["decision"] for r in generation[1]] == ["add"] and len(generation[0]) == 1
    assert aleto_evidence.model_line("A6 (C7)") == "a6" and aleto_evidence.model_line("Golf VII") == "golf"


def test_position_oem_is_never_readable_as_confirmed_without_its_status(widened):
    cat = widened[5]
    payload = deepcopy(de.contract(cat))
    for t in payload["types"]:
        status = {e["code"]: e for e in t["oem"]}
        for p in t["positions"]:
            assert all(status[c]["status"] != "source_linked" or status[c]["fitment"] == "modification" for c in p["oem"])
    for row in list(csv.reader(io.StringIO(de.positions_csv(cat))))[1:]:
        for code in filter(None, row[9].split("; ")):
            r = next(r for r in cat["included"] if r["name_uk"] == row[3] and "duplicate_of" not in r)
            entry = next(e for e in r["oem"] if e["code"] == code.rstrip("?*"))
            assert code == de.marked(entry)
    next(p for t in payload["types"] for p in t["positions"])["oem"].append("00000001")
    assert any(e.startswith("position OEM without a status") for e in de.validate_contract(payload))
