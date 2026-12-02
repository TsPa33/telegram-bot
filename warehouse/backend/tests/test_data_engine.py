"""Data Engine: sources -> one Master Catalogue contract. Real rules and real fixtures, no mocks."""
import csv
import io
import json
import re
from copy import deepcopy
from pathlib import Path

from app.services import data_engine as de
from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, TYPES, classify
from app.services.catalogue_carpot_sections import SECTIONS
from app.services.plan_parts_catalogue import CURATED, KIND_CODES, SUBS

FIXTURE = Path(__file__).parent / "fixtures" / "plan_parts_categories_volvo_9743_632.json"
RESULTS = json.loads(FIXTURE.read_text())["data"]["results"]
CONTROL = json.loads((FIXTURE.parent / "plan_parts_categories_xc90_107555.json").read_text())["data"]["results"]
ORACLE = json.loads((FIXTURE.parent / "oracle_types_xc90_107555.json").read_text())["oracle"]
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
        (Path(de.__file__).parents[1] / "data" / "xc90_107555_navigation.json").read_text())}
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
    assert [(o["code"], o["source"], o["status"]) for o in disc["oem"]] == [("31471034", "aleto", "source_linked")]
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
    source = Path(de.__file__).read_text().casefold()
    for brand in ("volvo", "bmw", "toyota", "renault", "daf", "audi", "skoda", "mercedes"):
        assert not re.search(r"\b" + brand + r"\b", source)
