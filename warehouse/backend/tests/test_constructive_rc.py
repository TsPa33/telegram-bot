"""Release candidate: trusted origin, three profile levels, join with source bindings. Run with --noconftest."""
import copy
import json
import re

import pytest

from app.services import constructive_profile as cp
from app.services import constructive_trust as ct
from app.services import data_engine
from app.services.canonical_base import digest
from app.services.constructive_contract import BY_CONSTRUCTION, V1_LABEL, strip_extension, to_contract_v1, to_integrated, validate_extension, validate_integrated
from app.services.constructive_engine import DATA, SECTIONS, VERSION, ProfileError, counts, decided_by, generate, main, master, validate_catalogue

M = master(); TRUST = ct.load(); KTYPE = {"ktype": 107555}
NAME = {}
for _t in M["types"].values():
    if _t["status"] == "accepted":
        NAME.setdefault(_t["name"], _t["id"])
VOLVO = json.loads((DATA / "profiles/volvo-xc90-ii-t6-awd.json").read_text(encoding="utf-8"))
TOW, DISC, MAF, PLUG, SUB, REST = (NAME[n] for n in ("Фаркоп", "Гальмівний диск", "Витратомір повітря", "Свічка запалювання", "Сабвуфер", "Підлокітник"))
VAF = next(i for n, i in NAME.items() if n.startswith("Витратомір повітря") and i != MAF)
INVENTED = dict(type_id=TOW, source="oracle", level="catalogue_link", scope="modification", subject=KTYPE, record="invented-record")


def where(c, tid):
    return next((s, r) for s in SECTIONS for r in c[s] if r["type_id"] == tid)


def link(tid, source="oracle", n=1):
    return dict(source=source, level="catalogue_link", scope="modification", subject=KTYPE, record=f"{source}:ktype:107555:{n}", type_id=tid)


def oem(code, status="source_linked", source="oracle", **k):
    return dict(code=code, raw=[code], source=source, status=status, fitment="modification" if status == "source_linked" else "generation", level="test", flags=[], **k)


def binding(tid, codes=(), positions=(), sources=("oracle",), **k):
    t = M["types"][tid]
    return {**dict(canonical_type_id=tid, name_uk=t["name"], category=t["category"], subcategory=t["subcategory"], kind="part", source_ids=None, merged_source_ids=[], sources=list(sources), source_category="raw",
                   placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=list(positions), quantity=None, position_missing=[], applicability="Підтверджено Oracle", unverified=False,
                   applicability_detail=dict(modification=dict(status="confirmed_single_source", ktype=107555, evidence=["oracle_modification"]), vin_configuration=dict(status="not_verified", depends_on_equipment=None, reasons=[]), blocks_receiving=False), oem=list(codes)), **k}


def at(position, side, codes, mount=()):
    return dict(position=position, side=side, mount=list(mount), unit=None, evidence=["market_title"], oem=list(codes), label_uk="")


def package(records=(), bindings=(), id="test", subject=KTYPE):
    return ct.seal(dict(id=id, version=1, subject=subject, origin=dict(title="test"), records=list(records), bindings=list(bindings)))


def trusting(*packages):
    return ct.extend(TRUST, packages=[ct.pin(p) for p in packages])


def volvo(**k):
    return generate(VOLVO["profile"], identity=VOLVO["identity"], evidence=VOLVO["evidence"], **k)


# ---------------------------------------------------------------- origin of source evidence
def test_the_invented_record_of_the_acceptance_review_confirms_nothing():
    c = volvo(source_evidence=[INVENTED])
    assert where(c, TOW)[0] == "unknown" and c["counts"]["confirmed_by_source"] == 0 and validate_catalogue(c) == []
    assert [(w["code"], w["reason"]) for w in c["warnings"] if "evidence" in w] == [("source_evidence_rejected", "record_not_in_a_trusted_package")]


@pytest.mark.parametrize("change", [dict(record="invented"), dict(type_id=DISC), dict(source="plan_parts"), dict(subject={"ktype": 12470}), dict(source="manufacturer_epc", level="manufacturer_catalogue"), dict(source="inspection", level="physical_inspection")])
def test_a_claim_must_equal_the_trusted_record(change):
    p = package([link(TOW)]); t = trusting(p)
    assert where(volvo(source_evidence=[link(TOW)], packages=[p], trust=t), TOW)[1]["state"] == "confirmed"
    c = volvo(source_evidence=[{**link(TOW), **change}], packages=[p], trust=t)
    assert c["counts"]["confirmed_by_source"] == 0 and any(w["code"] == "source_evidence_rejected" for w in c["warnings"])


def test_an_unregistered_changed_or_resealed_package_proves_nothing():
    p = package([link(TOW)]); changed = copy.deepcopy(p); changed["records"][0]["type_id"] = DISC
    for pkg, trust, why in ((p, TRUST, "package_not_registered"), (changed, trusting(p), "package_content_changed"), (ct.seal(changed), trusting(p), "package_content_changed"), ("text", TRUST, "not_a_source_package")):
        c = volvo(packages=[pkg], trust=trust)
        assert c["counts"]["confirmed_by_source"] == 0 and [w["reason"] for w in c["warnings"] if w["code"] == "source_package_rejected"] == [why]


def test_a_package_of_another_vehicle_is_not_used():
    p = package([dict(link(TOW), subject={"ktype": 12470})], subject={"ktype": 12470})
    assert volvo(packages=[p], trust=trusting(p))["counts"]["confirmed_by_source"] == 0


def reseal(c):
    c["counts"] = counts(c); c["content_sha256"] = digest({k: v for k, v in c.items() if k != "content_sha256"})
    return c


def test_a_forged_catalogue_with_a_correct_hash_is_detected():
    p = package([link(TOW)]); t = trusting(p); c = volvo(packages=[p], trust=t)
    assert validate_catalogue(c, [p], t) == []
    assert "another trusted registry" in validate_catalogue(c, [p])                     # a home-made registry is not the published one
    f = copy.deepcopy(c); f["trust"]["registry_sha256"] = TRUST["sha256"]
    assert "confirmed without confirming evidence: " + TOW in validate_catalogue(reseal(f), [p])
    g = volvo(); where(g, DISC)[1].update(state="confirmed", source_evidence=[dict(INVENTED, type_id=DISC, verdict="confirms", verdict_reason="confirmed_for_modification", origin="trusted_package")],
                                          confirmation=dict(scope="modification", level="catalogue_link", vin_configuration="not_verified"))
    assert "confirmed without confirming evidence: " + DISC in validate_catalogue(reseal(g))
    h = volvo(); u = where(h, TOW)[1]; h["unknown"].remove(u)
    h["included"].append({**copy.deepcopy(h["included"][0]), **{k: u[k] for k in ("type_id", "name_uk", "category", "subcategory", "kind", "role", "unit")}})
    assert "the constructive claim does not follow from the profile: " + TOW in validate_catalogue(reseal(h))


@pytest.mark.parametrize("path,change,why", [
    ("gearbox", dict(record="invented-record"), "not in the trusted registry"), ("gearbox", dict(level="vehicle_record"), "another evidence level"),
    ("steering_assist", dict(level="manufacturer_document", record="document:volvo-xc90-tech-sheet-2015-02-eu"), "does not state this value"),
    ("steering_assist", dict(level="regulation", record="inference:esc_661_2009"), "does not prove"), ("steering_assist", dict(level="vehicle_record", record="inference:nothing"), "unknown inference rule"),
    ("flags.esc", dict(level="vehicle_record"), "stronger than its premises")])
def test_a_documented_fact_is_checked_against_its_record(path, change, why):
    e = copy.deepcopy(VOLVO["evidence"]); e[path] = {**e.get(path, dict(source="x")), **change}
    with pytest.raises(ProfileError, match=why):
        generate(VOLVO["profile"], identity=VOLVO["identity"], evidence=e)


def test_documents_of_one_vehicle_do_not_serve_another():
    with pytest.raises(ProfileError, match="another vehicle"):
        generate(VOLVO["profile"], identity={"ktype": 12470}, evidence=VOLVO["evidence"])
    with pytest.raises(ValueError, match="contradicts"):
        ct.full_identity({"ktype": 107555, "engine": "D5244T"}, TRUST)


def test_the_registry_pins_its_documents(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    for d in (good, bad):
        d.mkdir()
        for n in ("registry.json", "documents.json"):
            (d / n).write_text((ct.DIRECTORY / n).read_text(encoding="utf-8"), encoding="utf-8")
    assert ct.load(good)["sha256"] == TRUST["sha256"]
    docs = json.loads((bad / "documents.json").read_text(encoding="utf-8")); docs["documents"][0]["facts"]["fuel"] = "diesel"; (bad / "documents.json").write_text(json.dumps(docs), encoding="utf-8")
    with pytest.raises(ct.TrustError, match="differ"):
        ct.load(bad)


def test_the_trusted_data_hold_no_vehicle_of_a_client():
    assert not [d["id"] for d in TRUST["documents"].values() if d["scope"] == "vin"]
    files = [p for p in DATA.parent.rglob("*.json") if {"trust", "profiles"} & set(p.parts)]
    assert len(files) == 10 and not any('"vin":' in p.read_text(encoding="utf-8") for p in files)
    assert not any(re.search(r"\b(?=[A-Z]*\d)(?=[A-Z0-9]*[A-Z])[A-HJ-NPR-Z0-9]{17}\b", p.read_text(encoding="utf-8")) for p in files)


# ---------------------------------------------------------------- three profile levels
def test_a_vehicle_is_created_without_a_single_answer():
    v = cp.create_vehicle(KTYPE); c = v["catalogue"]
    assert validate_catalogue(c) == [] and v["vehicle"]["identity"] == dict(ktype=107555, generation="volvo-xc90-ii", engine="B4204T27")
    assert c["counts"]["included_parts"] == c["counts"]["included_on_documented_facts"] > 250 and c["counts"]["included_on_unverified_facts"] == 0
    assert len(v["suggestions"]) == 3 and not v["vehicle"]["layers"]["vin"] and not v["vehicle"]["layers"]["assumption"]
    empty = cp.create_vehicle({"ktype": 1})                                              # nothing is known: the vehicle exists, and nothing is invented
    assert empty["catalogue"]["counts"]["included_types"] == empty["catalogue"]["counts"]["excluded"] == 0 and empty["suggestions"]


def test_the_model_profile_is_reused_and_one_vin_never_changes_it():
    base = cp.model_profile(KTYPE)
    a = cp.compose({**KTYPE, "vin": "A"}, vin_facts={"flags.subwoofer": True}); b = cp.compose({**KTYPE, "vin": "B"})
    assert a["profile"]["flags"]["subwoofer"] is True and a["layers"]["vin"] == ["flags.subwoofer"]
    assert b["profile"] == base["profile"] and b["evidence"] == base["evidence"] and not b["layers"]["vin"]
    assert a["model_profile_sha256"] == b["model_profile_sha256"] == base["sha256"] and cp.model_profile(KTYPE) == base and cp.model_profile({"ktype": 12470})["sha256"] != base["sha256"]


def test_every_fact_keeps_its_origin_scope_and_version():
    for p in sorted((DATA / "profiles").glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        for path, e in d["evidence"].items():
            assert e["layer"] in ("universal_rule", "model_profile", "vin", "assumption") and e["source"]
            if e["layer"] == "model_profile":
                doc = TRUST["documents"][e["record"]]
                assert (e["version"], e["scope"]) == (doc["version"], doc["scope"]) and cp.get_fact(d["profile"], path) == doc["facts"][path]
    assert {x["id"] for x in cp.model_profile(KTYPE)["documents"]} == {"oracle:passenger:107555", "repository:master_parts_reference_profiles.json#volvo-xc90-ii-2016-construction", "document:volvo-xc90-tech-sheet-2015-02-eu"}


def test_a_missing_fact_is_unknown_and_never_absent():
    c = cp.create_vehicle(KTYPE)["catalogue"]
    assert where(c, TOW)[0] == where(c, NAME["Люк даху"])[0] == "unknown"
    assert c["excluded"] and all(a["actual"] is not None for r in c["excluded"] for a in r["reason"]["facts"])


def test_an_unregistered_record_is_used_but_not_shown_as_documented():
    d = copy.deepcopy(TRUST["documents"]["oracle:passenger:12470"]); d.update(id="oracle:passenger:5", subject={"ktype": 5})
    v = cp.create_vehicle({"ktype": 5}, unregistered=[d]); c = v["catalogue"]
    assert c["counts"]["included_parts"] > 150 and c["counts"]["included_on_documented_facts"] < 5
    assert v["vehicle"]["evidence"]["fuel"]["level"] == "unregistered_record" and validate_catalogue(c) == []


def test_a_part_without_a_general_rule_is_decided_by_the_model_or_the_vehicle():
    bracket = next(i for i, b in M["basis"].items() if b["basis"] == "model_profile" and M["rules"][i]["requires"] == "engine")
    doc = dict(id="sheet", version=3, level="manufacturer_document", scope="generation", subject=dict(generation="volvo-xc90-ii"), title="sheet", facts={"components." + bracket: True})
    t = ct.extend(TRUST, documents=[doc]); c = cp.create_vehicle(KTYPE, trust=t)["catalogue"]; s, r = where(c, bracket)
    assert s == "included" and r["reason"]["code"] == "stated_component" and r["fact_evidence"] == ["manufacturer_document", "vehicle_record"] and r["quantity"] is None and validate_catalogue(c, trust=t) == []
    c = cp.create_vehicle({**KTYPE, "vin": "A"}, vin_facts={"components." + REST: False})["catalogue"]; s, r = where(c, REST)
    assert s == "excluded" and r["reason"]["code"] == "stated_absent" and validate_catalogue(c) == []
    with pytest.raises(ProfileError, match="unknown fact components"):
        generate(dict(kind="passenger", components={DISC: True}))                         # a type with a rule is decided by the rule
    assert where(generate(dict(powertrain="BEV", components={bracket: True})), bracket)[0] == "excluded"      # a necessary condition still holds


def test_all_priority_types_have_a_stated_basis():
    left = {i for i, t in M["types"].items() if t["status"] == "accepted" and t["commercially_significant"] and not M["rules"][i]["present"]}
    assert left == set(M["basis"]) and len(left) == 69
    for i, b in M["basis"].items():
        assert b["name"] == M["types"][i]["name"] and b["reason"] and (b["basis"] == "universal_rule") == (M["rules"][i]["role"] == "supply_form") and decided_by(i) == b["basis"]


# ---------------------------------------------------------------- join with source bindings
ROWS = [binding(DISC, [oem("31400000"), oem("31400001", "cross_type_conflict", "aleto", conflict_types=["x"])], [at("front", "left", ["31400000"]), at("unknown", "unknown", ["31400001"])]), binding(TOW, [oem("TOW1", "needs_review", "aleto")]),
        binding(SUB, [oem("SUB1", "generation_candidate", "aleto")], sources=["aleto"], applicability="Лише ринок цього покоління, потребує підтвердження", unverified=True), binding(MAF, [oem("M1")]), binding(VAF, [oem("V1")])]
LINKS = [link(DISC, n=1), link(TOW, n=2), link(MAF, n=3), link(VAF, n=4)]


@pytest.fixture(scope="module")
def joined():
    p = package(LINKS, ROWS); t = trusting(p); c = volvo(packages=[p], trust=t)
    return c, p, t, to_integrated(c, [p], t)


def by_id(payload):
    return {r["canonical_type_id"]: r for r in payload["types"]}


def test_the_join_keeps_ids_oem_levels_and_conflicts(joined):
    c, p, t, x = joined; rows = by_id(x)
    assert data_engine.validate_contract(x) == data_engine.validate_contract(strip_extension(x)) == validate_extension(x) == validate_integrated(x, c, [p], t) == []
    for b in ROWS:
        r = rows[b["canonical_type_id"]]
        assert r["oem"] == b["oem"] and r["sources"] == b["sources"] and r["constructive"]["source_row"]["positions"] == b["positions"]
    assert {i for i, r in rows.items() if r["oem"]} == {b["canonical_type_id"] for b in ROWS}
    assert [q["oem"] for q in rows[DISC]["positions"] if (q["position"], q["side"]) == ("front", "left")] == [["31400000"]]
    assert sum(len(q["oem"]) for q in rows[DISC]["positions"]) == 1 and rows[DISC]["quantity"] == 4


def test_the_origin_of_every_type_is_stated(joined):
    c, p, t, x = joined; rows = by_id(x)
    assert rows[TOW]["constructive"]["origin"] == "source" and rows[TOW]["applicability"] == "Підтверджено Oracle" and rows[TOW]["applicability_detail"]["modification"] == dict(status="confirmed_single_source", ktype=107555, evidence=["oracle_modification"])
    assert rows[DISC]["constructive"]["origin"] == "construction_and_source" and "constructive_rule" in rows[DISC]["applicability_detail"]["modification"]["evidence"]
    assert rows[PLUG]["constructive"]["origin"] == "construction" and rows[PLUG]["applicability"] == BY_CONSTRUCTION and not rows[PLUG]["oem"] and not rows[PLUG]["sources"]
    plain = by_id(to_contract_v1(c))                                                     # the same without the bindings
    assert plain[TOW]["applicability"] != BY_CONSTRUCTION and plain[TOW]["sources"] == ["oracle"] and "constructive_rule" not in plain[TOW]["applicability_detail"]["modification"]["evidence"]


def test_unproven_source_types_stay_candidates(joined):
    rows = by_id(joined[3])
    for i, state in ((SUB, "candidate"), (MAF, "conflict"), (VAF, "conflict")):
        assert rows[i]["constructive"]["state"] == state and rows[i]["constructive"]["proven"] is False and rows[i]["unverified"] and rows[i]["quantity"] is None and rows[i]["oem"]


def test_oem_never_decide_whether_a_part_is_there():
    states = []
    for codes in ([oem("X1")], []):
        p = package([], [binding(i, codes) for i in (TOW, DISC)]); t = trusting(p); c = volvo(packages=[p], trust=t)
        to_integrated(c, [p], t); states.append({r["type_id"]: s for s in SECTIONS for r in c[s]})
    assert states[0] == states[1] == {r["type_id"]: s for s in SECTIONS for r in volvo()[s]}


def test_a_changed_payload_is_detected(joined):
    c, p, t, x = joined

    def broken(change):
        y = copy.deepcopy(x); change(by_id(y), y); y["content_sha256"] = digest({k: v for k, v in y.items() if k != "content_sha256"})
        return validate_integrated(y, c, [p], t)
    assert "OEM differ from the source: " + PLUG in broken(lambda r, y: r[PLUG]["oem"].append(oem("31400000")))
    assert "lost type: " + TOW in broken(lambda r, y: y["types"].remove(r[TOW]))
    assert "origin of the type is misstated: " + TOW in broken(lambda r, y: r[TOW].update(applicability=BY_CONSTRUCTION))
    assert "a candidate is shown as a proven part: " + MAF in broken(lambda r, y: r[MAF].update(unverified=False))


def test_the_join_needs_the_packages_of_the_catalogue(joined):
    c, p, t, _ = joined
    for args in ((c, [], t), (c, [p]), (volvo(), [p], t)):
        with pytest.raises(ValueError):
            to_integrated(*args)


def test_v1_words_are_those_of_the_data_engine():
    assert all(V1_LABEL[k] == data_engine.SOURCE_LABEL[k] for k in (("oracle",), ("oracle", "plan.parts"))) and V1_LABEL[("plan.parts",)] == data_engine.KTYPE_LABEL


def test_cli_reads_only_registered_packages(tmp_path):
    p = tmp_path / "p.json"; p.write_text(json.dumps(package([link(TOW)]), ensure_ascii=False), encoding="utf-8")
    assert main([str(DATA / "profiles/volvo-xc90-ii-t6-awd.json"), str(tmp_path / "out"), "--package", str(p)]) == 0
    c = json.loads((tmp_path / "out/volvo-xc90-ii-t6-awd.json").read_text(encoding="utf-8"))
    assert c["counts"]["confirmed_by_source"] == 0 and c["engine"] == VERSION == "carpot.constructive-engine.1.0-rc.1" and any(w["code"] == "source_package_rejected" for w in c["warnings"])
