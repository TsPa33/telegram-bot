"""Source evidence, checks after the evidence, engine architecture, profiles from records. Run with --noconftest."""
import copy
import itertools
import json

import pytest

from app.services import constructive_evidence as ce
from app.services import constructive_profile as cp
from app.services import constructive_trust as ct
from app.services.constructive_contract import strip_extension, to_contract_v1, to_extended, validate_extension
from app.services.constructive_engine import DATA, SECTIONS, ProfileError, generate, master, validate, validate_catalogue
from app.services.data_engine import validate_contract

M = master(); POLICY = M["policy"]
DOCS = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted((DATA / "profiles").glob("*.json"))}
VOLVO = DOCS["volvo-xc90-ii-t6-awd"]
NAME = {}
for _t in M["types"].values():
    if _t["status"] == "accepted":
        NAME.setdefault(_t["name"], _t["id"])
MAF = "Витратомір повітря"
VOLUME = next(n for n in NAME if n.startswith("Витратомір повітря") and n != MAF)
GOOD = dict(source="oracle", level="catalogue_link", scope="modification", subject={"ktype": 107555}, record="oracle:passenger:107555:product:1")


def ev(name, **k):
    item = {**GOOD, "type_id": NAME[name], **k}
    item = {a: b for a, b in item.items() if b is not ...}
    return item if "record" in k else unique(item)


def unique(item):
    return dict(item, record=GOOD["record"] + ":" + ct.digest(item)[:12])


def trusted(items):
    """A registry that pins a package holding exactly these records: what a verified export of the source would contain."""
    rows = {(i["source"], i["record"]): i for i in items if i.get("source") and i.get("record", "").strip()}
    p = ct.seal(dict(id="test", version=1, subject={}, origin={}, records=[rows[k] for k in sorted(rows)], bindings=[]))
    return dict(packages=[p], trust=ct.extend(ct.load(), packages=[ct.pin(p)]))


def run(evidence=(), doc=VOLVO, **identity):
    t = trusted(evidence) if evidence else {}
    c = generate(doc["profile"], identity={**doc["identity"], **identity}, evidence=doc["evidence"], source_evidence=evidence, **t)
    assert validate_catalogue(c, **t) == []
    return c


def state(c, name):
    return next((s, r) for s in SECTIONS for r in c[s] if r["type_id"] == NAME[name])


# ---------------------------------------------------------------- P1: what counts as evidence
@pytest.mark.parametrize("change,reason", [
    (dict(source="some-site"), "unknown_source"), (dict(source=""), "missing_source"), (dict(source=...), "missing_source"), (dict(level=...), "missing_level"), (dict(level="certain"), "level_not_allowed_for_source"),
    (dict(level="physical_inspection"), "level_not_allowed_for_source"), (dict(scope=...), "missing_scope"), (dict(scope="planet"), "unknown_scope"), (dict(scope="vin", subject={"vin": "X"}), "scope_exceeds_source"), (dict(record=...), "missing_record"), (dict(record="  "), "missing_record"),
    (dict(subject={"ktype": 1}), "subject_mismatch"), (dict(subject={"colour": "red"}), "subject_key_not_allowed"), (dict(subject={"ktype": True}), "subject_invalid"), (dict(trust_me=True), "unknown_field"), (dict(source_id=82), "exactly_one_of_type_id_and_source_id"), (dict(type_id=...), "exactly_one_of_type_id_and_source_id"),
    (dict(type_id=..., source_id="82"), "source_id_outside_prd_space"), (dict(source="aleto", level="market_observation", scope="generation", subject={"generation": "XC90 II"}, type_id=..., source_id=82), "source_id_outside_prd_space"),
    (dict(source="aleto", level="market_observation"), "scope_exceeds_source"), (dict(source="aleto", level="catalogue_link", scope="generation"), "level_not_allowed_for_source")])
def test_evidence_outside_the_schema_is_rejected_and_reported(change, reason):
    c, base = run([ev("Фаркоп", **change)]), run()
    assert [w["reason"] for w in c["warnings"] if w["code"] == "source_evidence_rejected"] == [reason]
    for s in SECTIONS:
        assert [r["type_id"] for r in c[s]] == [r["type_id"] for r in base[s]]
    assert c["counts"]["confirmed_by_source"] == 0


@pytest.mark.parametrize("change,reason", [
    (dict(level="unverified"), "level_does_not_confirm"), (dict(scope="generation", subject={"oracle_model": 1}), "subject_not_in_identity"), (dict(scope="model", subject={"model": "XC90"}), "scope_does_not_confirm"), (dict(scope="unspecified", subject=...), "scope_does_not_confirm"),
    (dict(subject=...), "subject_missing"), (dict(subject={"frame": "ABC"}), "subject_not_in_identity"), (dict(source="aleto", level="market_observation", scope="generation", subject={"generation": "volvo-xc90-ii"}), "level_does_not_confirm"), (dict(source="owner", level="unverified", scope="vin", subject={"vin": "X"}), "level_does_not_confirm")])
def test_weak_evidence_supports_but_never_confirms(change, reason):
    if change.get("scope") == "generation" and reason == "subject_not_in_identity":
        reason = "scope_does_not_confirm"                                     # a generation link does not confirm whatever the subject is
    c = run([ev("Фаркоп", **change), ev("Гальмівний диск", **change)])
    s, r = state(c, "Фаркоп")
    assert s == "unknown" and [(e["verdict"], e["verdict_reason"]) for e in r["source_evidence"]] == [("supports", reason)]
    s, r = state(c, "Гальмівний диск")
    assert s == "included" and r["state"] == "constructive" and r["confirmation"] is None and len(r["source_evidence"]) == 1
    assert c["counts"]["confirmed_by_source"] == 0 and c["counts"]["candidates_not_confirmed"] == 1 and c["counts"]["included_parts"] == run()["counts"]["included_parts"]


def test_any_combination_of_level_scope_and_subject_confirms_only_the_allowed_ones():
    seen = set()
    for source, level, scope, subject in itertools.product(POLICY["sources"], POLICY["levels"], POLICY["scopes"], ({"ktype": 107555}, {"ktype": 1}, {"vin": "V1"}, {"vin": "V2"}, {})):
        item = dict(source=source, level=level, scope=scope, subject=subject, record="r", type_id=NAME["Фаркоп"])
        if ce.assess(item, {"ktype": 107555, "vin": "V1"}, POLICY, {(source, "r"): item})[0] == "confirms":
            assert ce.assess(item, {"ktype": 107555, "vin": "V1"}, POLICY, {}) == ("rejected", "record_not_in_a_trusted_package")
            seen.add((source, level, scope)); assert subject in ({"ktype": 107555}, {"vin": "V1"})
    assert seen == {("oracle", "catalogue_link", "modification"), ("plan_parts", "catalogue_link", "modification"), ("manufacturer_epc", "manufacturer_catalogue", "modification"), ("manufacturer_epc", "manufacturer_catalogue", "vin"),
                    ("inspection", "physical_inspection", "modification"), ("inspection", "physical_inspection", "vin")}


def test_a_modification_link_is_not_a_vin_confirmation():
    c = run([ev("Фаркоп"), ev("Гальмівний диск", source="inspection", level="physical_inspection", scope="vin", subject={"vin": "TESTVIN"}, record="inspection:1")], vin="TESTVIN")
    assert state(c, "Фаркоп")[1]["confirmation"] == dict(scope="modification", level="catalogue_link", vin_configuration="not_verified")
    assert state(c, "Гальмівний диск")[1]["confirmation"]["vin_configuration"] == "verified"
    assert (c["counts"]["confirmed_by_source"], c["counts"]["confirmed_for_vin"]) == (2, 1)


def test_sources_confirm_and_add_but_never_remove():
    base = run(); prd = lambda n: next(k for k, v in M["prd"].items() if v == NAME[n])
    c = run([ev("Гальмівний диск", type_id=..., source_id=prd("Гальмівний диск")), ev("Фаркоп"), ev("Фаркоп"), ev("Гальмівний барабан"), ev("Фаркоп", type_id=..., source_id=999999999), ev("Фаркоп", type_id="no-such-type")])
    assert {r["type_id"] for r in base["included"]} <= {r["type_id"] for r in c["included"]}
    s, r = state(c, "Фаркоп")
    assert s == "included" and r["reason"]["code"] == "added_by_source" and r["quantity"] is None and len(r["source_evidence"]) == 1
    assert state(c, "Гальмівний барабан")[0] == "excluded" and [w["code"] for w in c["warnings"] if "source" in w["code"]] == ["source_without_accepted_type"] * 2 + ["source_conflicts_with_profile"]
    assert c["counts"]["included_by_source_only"] == 1 and c["counts"]["included_on_documented_facts"] == base["counts"]["included_on_documented_facts"]


def test_a_forged_confirmation_is_detected():
    c = run([ev("Фаркоп", level="unverified")]); r = state(c, "Гальмівний диск")[1]
    r.update(state="confirmed", source_evidence=[dict(ev("Гальмівний диск", level="unverified"), verdict="confirms", verdict_reason="forged")])
    assert "confirmed without confirming evidence: " + r["type_id"] in validate_catalogue(c)


# ---------------------------------------------------------------- P2: checks after the evidence
def test_two_exclusive_air_meters_from_sources_go_to_review_together():
    assert state(run(), MAF)[0] == state(run(), VOLUME)[0] == "unknown"
    for order in ([MAF, VOLUME], [VOLUME, MAF]):
        c = run([ev(n) for n in order])
        for name, other in ((MAF, VOLUME), (VOLUME, MAF)):
            s, r = state(c, name)
            assert s == "review" and r["reason"]["code"] == "mutually_exclusive" and r["reason"]["conflict"]["with_types"] == [NAME[other]] and r["source_evidence"] and r["clarify"]
        assert c["counts"]["confirmed_by_source"] == 0 and c["counts"]["review"] == 2
    assert run([ev(n) for n in (MAF, VOLUME)])["content_sha256"] == run([ev(n) for n in (VOLUME, MAF)])["content_sha256"]
    assert state(run([ev(MAF)]), MAF)[0] == "included"                          # a single candidate has no rival


def test_the_constructively_proven_type_wins_over_a_source_candidate():
    d = copy.deepcopy(VOLVO); d["profile"]["air_metering"] = "mass_flow" if "mass_flow" in M["facts"]["enums"]["air_metering"]["values"] else next(v for v in M["facts"]["enums"]["air_metering"]["values"] if v != "manifold_pressure")
    d["evidence"]["air_metering"] = dict(level="given", source="test")
    c = run([ev(MAF), ev(VOLUME)], doc=d); proven = [n for n in (MAF, VOLUME) if state(run(doc=d), n)[0] == "included"]
    assert len(proven) == 1 and state(c, proven[0])[0] == "included"
    assert state(c, next(n for n in (MAF, VOLUME) if n not in proven))[0] in ("excluded", "review")


def test_every_exclusive_pair_is_kept_out_of_the_included_set():
    for doc in DOCS.values():
        subject = {k: v for k, v in doc["identity"].items() if k in POLICY["subject_keys"]["modification"]} or {"ktype": 5}
        identity = {**doc["identity"], **subject}
        for group in M["constraints"]["exclusive"]:
            e = [unique(dict(GOOD, subject=dict([next(iter(subject.items()))]), type_id=i)) for i in group["ids"]]
            before = {r["type_id"] for r in run(doc=doc, **identity)["included"]}; c = run(e, doc=doc, **identity); after = {r["type_id"] for r in c["included"]}
            assert len(after & set(group["ids"])) <= 1 and before <= after


def test_all_types_confirmed_at_once_still_give_a_consistent_catalogue():
    for doc in (d for d in DOCS.values() if "ktype" not in d["identity"]):
        identity = {**doc["identity"], "ktype": 5}; base = run(doc=doc, ktype=5)
        items = [unique(dict(GOOD, subject={"ktype": 5}, type_id=i)) for i in M["rules"]]; t = trusted(items)
        c = generate(doc["profile"], identity=identity, evidence=doc["evidence"], source_evidence=items, **t)
        assert validate_catalogue(c, **t) == [] and {r["type_id"] for r in base["included"]} <= {r["type_id"] for r in c["included"]} and {r["type_id"] for r in base["excluded"]} <= {r["type_id"] for r in c["excluded"]}
        assert c["counts"]["review"] > 0 and all(r["reason"]["conflict"]["message"] for r in c["review"])


def test_candidates_that_need_different_vehicles_go_to_review():
    bmw = DOCS["bmw-328i-f30"]; e = lambda n: ev(n, subject={"ktype": 12470})
    c = run([e("Механічна КПП"), e("Гідротрансформатор")], doc=bmw)
    assert state(c, "Механічна КПП")[0] == state(c, "Гідротрансформатор")[0] == "review"
    assert "gearbox" in state(c, "Гідротрансформатор")[1]["clarify"]


def test_a_candidate_that_depends_on_an_absent_part_goes_to_review():
    for d in M["constraints"]["depends"]:
        for doc in (d for d in DOCS.values() if "ktype" not in d["identity"]):
            base = run(doc=doc, ktype=5); where = {r["type_id"]: s for s in SECTIONS for r in base[s]}
            if where[d["type_id"]] == "unknown" and where[d["on"]] == "excluded":
                c = run([unique(dict(GOOD, subject={"ktype": 5}, type_id=d["type_id"]))], doc=doc, ktype=5)
                assert d["type_id"] in {r["type_id"] for r in c["review"]}


# ---------------------------------------------------------------- P3: architecture, units, supply forms
ICE = dict(kind="passenger", powertrain="ICE", fuel="petrol")
CRANK = ("Колінчастий вал", "Блок циліндрів", "Поршень", "Шатун", "Шатунний підшипник", "Поршневе кільце", "Розподільний вал", "Головка блока циліндрів", "Комплект корінних підшипників колінвала")


def test_a_combustion_powertrain_alone_proves_no_crank_mechanism():
    c = generate(ICE)
    assert {state(c, n)[0] for n in CRANK} == {"unknown"}
    assert "engine_architecture" in state(c, "Колінчастий вал")[1]["clarify"]


def test_engine_architecture_decides_the_crank_mechanism():
    piston, rotary = generate({**ICE, "engine_architecture": "four_stroke_poppet"}), generate({**ICE, "engine_architecture": "rotary"})
    assert {state(piston, n)[0] for n in CRANK} == {"included"} and {state(rotary, n)[0] for n in CRANK} == {"excluded"}
    assert state(generate({**ICE, "engine_architecture": "two_stroke"}), "Колінчастий вал")[0] == "included" and state(generate({**ICE, "engine_architecture": "two_stroke"}), "Розподільний вал")[0] == "excluded"
    with pytest.raises(ProfileError, match="engine_architecture"):
        validate({**ICE, "engine_architecture": "rotary", "cylinder_layout": "inline"})
    with pytest.raises(ProfileError, match="bev"):
        validate({"powertrain": "BEV", "engine_architecture": "four_stroke_poppet"})


def test_drive_parts_need_their_own_facts():
    c = generate({**ICE, "engine_architecture": "four_stroke_poppet"})
    for name in ("Ремінь ГРМ", "Ланцюг ГРМ", "Шків колінчастого вала", "Маховик", "Гальмівний диск", "Привід колеса", "Амортизатор", "Карданний вал", "Лямбда-зонд", "Провід запалювання"):
        assert state(c, name)[0] == "unknown", name


def test_quantities_count_the_stated_unit():
    c = run(); n = VOLVO["profile"]["counts"]["cylinders"]
    for name, unit, quantity in (("Шатун", "piece", n), ("Поршень", "piece", n), ("Шатунний підшипник", "half_shell", 2 * n), ("Комплект корінних підшипників колінвала", "shell_set_per_engine", None), ("Гальмівні колодки", "axle_set", 2)):
        r = state(c, name)[1]
        assert (r["unit"], r["quantity"]) == (unit, quantity), name
    assert {t["unit"] for t in M["types"].values() if "unit" in t} <= set(json.loads((DATA / "types.json").read_text(encoding="utf-8"))["units"])


def test_a_supply_form_never_adds_a_physical_place():
    forms = {i: r for i, r in M["rules"].items() if r["role"] == "supply_form"}
    assert len(forms) == 10
    for doc in DOCS.values():
        c = run(doc=doc); where = {r["type_id"]: s for s in SECTIONS for r in c[s]}
        for r in c["supply_forms"]:
            assert "positions" not in r and {where[i] for i in r["supply_form_of"]} == {"included"}
        assert not set(forms) & {r["type_id"] for r in c["included"]}
    c = run([ev("Поршень із шатуном")]); r = state(c, "Поршень із шатуном")
    assert r[0] == "supply_forms" and r[1]["confirmation"] and c["counts"]["physical_positions"] == run()["counts"]["physical_positions"]


def test_roles_are_declared_for_every_rule():
    roles = json.loads((DATA / "rules.json").read_text(encoding="utf-8"))["roles"]
    assert {r["role"] for r in M["rules"].values()} == set(roles)
    for r in M["rules"].values():
        assert (r["role"] == "design_dependent") <= (r["present"] is None)


# ---------------------------------------------------------------- profiles
def record(items, car=1, kind="passenger"):
    return dict(source="oracle", kind=kind, source_modification_id=car, truncated=False, vehicle_identity_only=True, fitment_verified=False, items=[dict(attribute_type=a, display_value=b) for a, b in items])


PETROL = [("ConstructionInterval", "09.2014 - "), ("NumberOfValves", "4"), ("NumberOfCylinders", "4"), ("EngineType", "Бензиновый двигатель"), ("DriveType", "Привод на все колеса"), ("FuelType", "бензин"), ("FuelMixture", "Непосредственный впрыск"), ("KBANumber", "0000 AAA")]


def built(items, *documents, car=1):
    """Model profile of K-Type ``car`` from a registry that holds this record and these documents."""
    trust = ct.make([cp.document_from_oracle(record(items, car), kind="passenger", car_id=car), *documents])
    return cp.model_profile({"ktype": car}, trust=trust), trust


def sheet(id="sheet", **facts):
    return dict(id=id, version=1, level="manufacturer_document", scope="modification", subject={"ktype": 1}, title="sheet", facts=facts)


def test_a_profile_is_built_from_a_modification_record():
    b, trust = built(PETROL); p, e = b["profile"], b["evidence"]
    assert (p["powertrain"], p["fuel"], p["fuel_system"], p["drive"], p["year_from"], p["engine_architecture"], p["type_approval"]) == ("ICE", "petrol", "direct_injection", "awd", 2014, "four_stroke_poppet", "unece")
    assert p["counts"] == dict(cylinders=4, intake_valves=8, exhaust_valves=8) and [a["driven"] for a in p["axles"]] == [True, True]
    assert e["counts.intake_valves"]["level"] == "vehicle_record" and e["counts.intake_valves"]["derived_from"] and e["flags.tpms"]["level"] == "regulation" and "*" not in e
    assert not {"body", "gearbox", "side_doors", "ignition"} & set(p)
    c = generate(p, identity={"ktype": 1}, evidence=e, trust=trust)
    assert c["counts"]["included_on_unverified_facts"] == 0 < c["counts"]["included_on_documented_facts"] and state(c, "Шатун")[1]["quantity"] == 4


def test_ambiguous_attributes_prove_nothing():
    b, trust = built([*PETROL, ("NumberOfValves", "2"), ("DriveType", "Привод на задние колеса"), ("KBANumber", "0000 BBB")])
    assert not {"drive", "valves_per_cylinder", "engine_architecture"} & set(b["profile"]) and {u["attribute"] for u in trust["documents"]["oracle:passenger:1"]["unresolved"]} == {"NumberOfValves", "DriveType"}
    assert "fuel_system" not in built([("EngineType", "Бензиновый двигатель"), ("FuelType", "бензин"), ("FuelMixture", "Впрыскивание во впускной коллектор/Карбюратор")])[0]["profile"]
    with pytest.raises(ValueError):
        cp.document_from_oracle(dict(record(PETROL), truncated=True), kind="passenger", car_id=1)
    with pytest.raises(ValueError):
        cp.document_from_oracle(record(PETROL), kind="passenger", car_id=2)


def test_a_document_cannot_silently_override_the_record():
    assert built(PETROL, sheet(gearbox="automatic"))[0]["evidence"]["gearbox"]["level"] == "manufacturer_document"
    b = built(PETROL, sheet(drive="fwd"))[0]
    assert b["profile"]["drive"] == "awd" and [(x["fact"], x["kept"], x["values"]) for x in b["conflicts"]] == [("drive", "awd", ["awd", "fwd"])]
    b = built(PETROL, sheet(gearbox="automatic"), sheet("sheet2", gearbox="manual"))[0]        # equal documents disagree: the fact stays unknown
    assert "gearbox" not in b["profile"] and b["conflicts"][0]["kept"] is None


def test_a_derived_fact_is_not_stronger_than_its_premises():
    p, e, log = cp.derive(dict(kind="passenger", drive="fwd", axles=[{}, {}]), {"*": dict(level="vehicle_record", source="r", record="r"), "drive": dict(level="model_knowledge", source="guess")})
    assert e["axles.1.driven"]["level"] == "model_knowledge" and e["brake_medium"]["level"] == "vehicle_record" and log
    with pytest.raises(ProfileError, match="fwd_axles"):
        cp.derive(dict(kind="passenger", drive="fwd", axles=[{"driven": False}, {}]), {"*": dict(level="given", source="t")})


def test_a_documented_fact_needs_a_traceable_record():
    for level in (k for k, v in M["facts"]["evidence_levels"].items() if v["documented"]):
        with pytest.raises(ProfileError, match="without a traceable record"):
            validate({"fuel": "petrol"}, {"fuel": dict(level=level, source="somebody")})
        e = {"fuel": dict(level=level, source="somebody", record="id")}; trust = ct.make([dict(sheet("id", fuel="petrol"), level=level)])
        validate({"fuel": "petrol"}, e, {"ktype": 1}, trust)
        for fuel, ktype, registry, why in (("petrol", 1, None, "not in the trusted registry"), ("petrol", 2, trust, "another vehicle"), ("diesel", 1, trust, "does not state")):
            with pytest.raises(ProfileError, match=why):
                validate({"fuel": fuel}, e, {"ktype": ktype}, registry)
    with pytest.raises(ProfileError):
        validate({"fuel": "petrol"}, {"fuel": dict(level="certain", source="somebody", record="id")})


def test_general_knowledge_is_never_shown_as_documented():
    for d in DOCS.values():
        classes = cp.fact_classes(d["profile"], d["evidence"])
        for path in classes["automatic"] + classes["derived"] + classes["documented"]:
            assert cp.fact_evidence(path, d["evidence"])["record"]
    e = VOLVO["evidence"]
    assert e["gearbox"]["level"] == "manufacturer_document" and cp.fact_evidence("steering_assist", e)["level"] == cp.fact_evidence("ignition", e)["level"] == "model_knowledge"
    assert {cp.fact_evidence(p, DOCS["nissan-leaf-ze0"]["evidence"])["level"] for p in ("steering_assist", "flags.cruise")} == {"generation_record"}       # a press kit of another market


def test_the_question_plan_is_short_and_never_asks_about_one_part():
    questions = json.loads((DATA / "questions.json").read_text(encoding="utf-8"))["questions"]
    known = [f for q in questions for f in q["facts"]]
    assert len(known) == len(set(known)) and len(questions) <= 21 and not any(n.casefold() in q["text"].casefold().split(": ")[0] for q in questions for n in ("запчастин",))
    for d in DOCS.values():
        plan = cp.question_plan(d["profile"])
        assert len(plan["questions"]) <= 21 and plan["questions"][-1]["cumulative"] == plan["determinable"] and plan["determinable"] > 50
        gain = [q["types_determinable"] for q in plan["questions"]]
        assert sum(gain[:8]) > 0.6 * plan["determinable"]


def test_answers_move_types_out_of_unknown_and_stay_unverified():
    before = cp.create_vehicle({"ktype": 107555})["catalogue"]
    v = cp.create_vehicle({"ktype": 107555, "vin": "TESTVIN"}, vin_facts={"flags.subwoofer": True, "flags.microphone": True, "flags.audio_amplifier": False, "gearbox": "manual", "flags.magic": True}); c = v["catalogue"]
    assert state(c, "Сабвуфер")[0] == "included" and state(c, "Сабвуфер")[1]["fact_evidence"] == ["owner_statement", "vehicle_record"]
    assert c["counts"]["included_on_documented_facts"] == before["counts"]["included_on_documented_facts"] and c["counts"]["included_on_unverified_facts"] > before["counts"]["included_on_unverified_facts"]
    assert c["profile"]["gearbox"] == "automatic" and {x["fact"]: x["reason"] for x in v["vehicle"]["conflicts"]} == {"gearbox": "statement_contradicts_a_document", "flags.magic": "statement_not_applicable"}


# ---------------------------------------------------------------- contract extension
def test_the_extension_leaves_v1_untouched():
    for d in DOCS.values():
        c = run(doc=d); x = to_extended(c)
        assert validate_contract(x) == [] and validate_extension(x) == [] and strip_extension(x) == to_contract_v1(c)
        assert len(x["types"]) == len(c["included"]) and len(x["constructive"]["unknown_types"]) == len(c["unknown"]) and x["constructive"]["versions"] == M["version"]
    truck = to_extended(run(doc=DOCS["daf-xf105-460-ft"]))
    tire = next(t for t in truck["types"] if t["canonical_type_id"] == NAME["Шина"])
    assert sorted({p["constructive"]["axle"] for p in tire["positions"]}) == [1, 2] and len({p["constructive"]["place"] for p in tire["positions"]}) == 6
    broken = copy.deepcopy(truck); broken["types"][0]["constructive"]["reason"] = {}
    assert "content hash mismatch" in validate_extension(broken) and any(e.startswith("unproven") for e in validate_extension(broken)) and validate_extension(to_contract_v1(run())) == ["extension is missing or incomplete"]
