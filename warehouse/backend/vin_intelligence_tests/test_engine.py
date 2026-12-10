"""VIN Intelligence unit tests: validation, providers (pure parts), evidence, resolver,
questions and the whole pipeline on fixtures. No database, no network."""
import pytest

from app.services.vin_intelligence import engine as eng
from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz
from app.services.vin_intelligence import questions as qs
from app.services.vin_intelligence import resolver
from app.services.vin_intelligence import vin as vinmod
from app.services.vin_intelligence.providers import astra, nhtsa_local, rules
from app.services.vin_intelligence.providers.base import NO_DATA, UNAVAILABLE

from fixtures import (FakeCatalogue, FakeProvider, astra_daf_rows, daf_candidates, obs, volvo_candidates)

DAF = "XLRTE47MS0E774889"
VOLVO = "YV4A22PK2G1092943"


# --- Stage A ----------------------------------------------------------------
def test_european_vin_is_valid_without_us_check_digit_or_year():
    v = vinmod.validate(DAF)
    assert v["valid"] and v["region"] == "europe" and v["check_digit"] == "not_applicable"
    assert v["north_america_model_year"] is None                 # position 10 '0' is not read as a year


@pytest.mark.parametrize("raw,error", [("", "length"), ("XLRTE47MS0E77488", "length"), ("XLRTE47MS0E77488O", "characters"),
                                       ("XLRTE47MS0E7748I9", "characters")])
def test_invalid_vins(raw, error):
    assert vinmod.validate(raw)["errors"] == [error]


def test_normalization_and_north_america_rules():
    assert vinmod.normalize(" xlrte47ms0-e774889 ") == DAF
    v = vinmod.validate("1FTFW1ET5DFC10312")
    assert v["region"] == "north_america" and v["north_america_model_year"] == 2013
    assert vinmod.wmi("1A9ABCDEFGH123456") == "1A9123"            # small manufacturer WMI


# --- normalization ------------------------------------------------------------
def test_units_and_codes():
    assert nz.power_kw("462 PS") == pytest.approx(339.8, abs=0.1)
    assert nz.power_kw("316", "hp") == pytest.approx(235.6, abs=0.1)
    assert nz.displacement_compatible(1969, 2000) and not nz.displacement_compatible(1969, 1984)
    assert nz.engine_relation("MX340S2", "MX340") == "family"
    assert nz.engine_relation("B4204T27", "B4204T2") == "mismatch"
    assert nz.engine_code("B 4204 T27") == "B4204T27"
    assert nz.engine_code("BKD") is None and nz.engine_code("BKD", designated=True) == "BKD"
    assert nz.engine_code("TDI", designated=True) is None
    assert nz.drive("Привод на передние колеса") == "FWD" and nz.drive("Полный привод") == "AWD"
    assert nz.drive("AWD/All-Wheel Drive") == "AWD"
    assert nz.fuel("Бензиновый двигатель") == "petrol" and nz.fuel("Hybrid") is None
    assert nz.electrification("Mild HEV (Hybrid Electric Vehicle)") == "mhev"
    assert nz.axle_configuration("XF105.460 4x2") == "4x2"


# --- NHTSA (pure) -------------------------------------------------------------
VOLVO_DECODE = {"Error Code": "0", "Make": "VOLVO", "Model": "XC90", "Model Year": "2016", "Trim": "SV42 Momentum",
                "Trim2": "Hybrid", "Engine Model": "B4204T27", "Displacement (CC)": "2000", "Engine Brake (hp) From": "316",
                "Fuel Type - Primary": "Gasoline", "Drive Type": "AWD/All-Wheel Drive",
                "Vehicle Type": "MULTIPURPOSE PASSENGER VEHICLE (MPV)"}


def test_nhtsa_internal_hybrid_contradiction_is_only_a_hint():
    observations, detail = nhtsa_local.observations_from_decode(VOLVO_DECODE, vinmod.validate(VOLVO))
    hint = [o for o in observations if o.field == "electrification"]
    assert hint and hint[0].reliability < 40
    facts = ev.merge(observations)
    assert facts["electrification"].status == "hint" and not facts["electrification"].hard
    assert facts["engine_code"].value == "B4204T27"
    assert detail["notes"][0]["reason"] == "trim_mentions_hybrid_without_electrification_level"


def test_nhtsa_wrong_european_year_is_discarded():
    rows = {"Error Code": "8", "Make": "AUDI", "Model Year": "1989", "Vehicle Type": "PASSENGER CAR"}
    observations, detail = nhtsa_local.observations_from_decode(rows, vinmod.validate("WAUZZZ4M0KD000001"))
    assert not [o for o in observations if o.field == "year"]
    assert detail["notes"][0]["field"] == "year"


# --- ASTRA (pure) -------------------------------------------------------------
def test_astra_positional_inference_excludes_6x2_and_dedupes_tas_targa():
    rows, positional = astra_daf_rows()
    observations, kept, excluded, detail = astra.analyse(vinmod.validate(DAF), rows, positional)
    assert {c["axle_configuration"] for c in kept} == {"4x2"}
    assert {c["approval"] for c in excluded} == {"3DA221", "3DA223"}
    assert detail["sources_per_approval"]["both"] == 4             # TAS+TARGA merged per approval
    facts = ev.merge(observations)
    assert facts["body"].value == "tractor" and facts["fuel"].value == "diesel"
    assert "power_kw" not in facts                                 # 300/340/375: no consensus, no fact
    # TAS and TARGA are ONE independence group: no corroboration bonus
    assert all(o.group == "astra" for o in observations)


def test_weak_and_duplicate_sources_do_not_corroborate():
    a = obs("power_kw", 340.0, "astra", group="astra", reliability=65)
    b = obs("power_kw", 340.0, "astra-targa", group="astra", reliability=65)
    assert ev.merge([a, b])["power_kw"].reliability == 65
    c = obs("power_kw", 340.0, "nhtsa", group="nhtsa", reliability=60)
    assert ev.merge([a, c])["power_kw"].reliability == 70


def test_conflict_between_independent_sources():
    facts = ev.merge([obs("drive", "AWD", "nhtsa", reliability=60), obs("drive", "FWD", "astra", group="astra", reliability=65)])
    assert facts["drive"].status == "conflict" and not facts["drive"].hard


# --- rules ----------------------------------------------------------------------
def test_rules_are_declarative_sourced_and_tested():
    loaded = rules.load_rules()
    assert {r["id"] for r in loaded} >= {"daf-xlr-structure", "na-model-year-position-10"}
    for rule in loaded:
        assert rule["source"] and rule["scope"] is not None
        for case in rule["tests"]:
            found = {o.field: o.value for o in rules.apply([rule], vinmod.validate(case["vin"]))}
            for field, value in case["expect"].items():
                assert found[field] == value


def test_unverified_rule_never_filters():
    observations = rules.apply(rules.load_rules(), vinmod.validate(DAF))
    assert observations and all(o.evidence_type == ev.UNVERIFIED_RULE and o.reliability == 0 for o in observations)
    facts = ev.merge(observations)
    assert all(not f.hard for f in facts.values())


# --- resolver + questions: DAF ----------------------------------------------------
def daf_engine(**kw):
    rows, positional = astra_daf_rows()
    observations, kept, _, _ = astra.analyse(vinmod.validate(DAF), rows, positional)
    return eng.Engine([FakeProvider("astra_tas_targa", observations, kept), FakeProvider("nhtsa_vpic_local", status=NO_DATA)],
                      FakeCatalogue(daf_candidates()), **kw)


def test_daf_narrows_to_three_ft_and_asks_power():
    r = daf_engine().identify(DAF)
    assert r["status"] == eng.AMBIGUOUS
    assert [c["source_modification_id"] for c in sorted(r["candidates"], key=lambda c: c["source_modification_id"])] == [8387, 8388, 8389]
    excluded = {c["source_modification_id"]: c["excluded_by"] for c in r["excluded"]}
    assert "body" in excluded[8391] and "axle_configuration" in excluded[9649]
    assert r["question"]["field"] == "power_kw"
    assert len(r["question"]["options"]) == 4 and r["question"]["options"][-1]["label"] == "Не знаю"
    assert "year" not in r["facts"]                                   # 2007 is never invented
    assert r["paid_requests"] == 0 and not r["can_add"]


def test_daf_power_answer_resolves_8387():
    r = daf_engine().identify(DAF, answers={"power_kw": 340})
    assert r["status"] == eng.RESOLVED and r["can_add"]
    assert r["candidates"][0]["source_modification_id"] == 8387
    assert r["facts"]["power_kw"]["status"] == "confirmed"


def test_dont_know_answer_keeps_candidates():
    assert len(qs.apply_answer("power_kw", None, daf_candidates())) == len(daf_candidates())


def test_question_is_never_about_a_known_or_non_splitting_field():
    rows, positional = astra_daf_rows()
    observations, kept, _, _ = astra.analyse(vinmod.validate(DAF), rows, positional)
    facts = ev.merge(observations)
    three = [c for c in daf_candidates() if c["source_modification_id"] in (8387, 8388, 8389)]
    q = qs.next_question(three, facts)
    assert q["field"] == "power_kw"                                   # all diesel/4x2: never asked
    assert qs.next_question(three[:1], facts) is None


# --- Volvo: hybrid safety, catalogue gap --------------------------------------------
def volvo_engine(extra=(), candidates=None, **kw):
    observations, _ = nhtsa_local.observations_from_decode(VOLVO_DECODE, vinmod.validate(VOLVO))
    return eng.Engine([FakeProvider("nhtsa_vpic_local", [*observations, *extra])],
                      FakeCatalogue(candidates if candidates is not None else volvo_candidates()), **kw)


def test_volvo_t6_ranked_first_and_hybrid_hint_asked():
    r = volvo_engine().identify(VOLVO)
    ids = [c["source_modification_id"] for c in r["candidates"]]
    assert ids[0] == 107555 and 107556 not in ids and 107557 not in ids   # T5 power, D5 fuel/code excluded
    assert set(ids) <= {107555, 117609}
    assert r["question"]["field"] == "electrification"


def test_volvo_hybrid_answer_no_resolves_107555():
    r = volvo_engine().identify(VOLVO, answers={"electrification": "no"})
    assert r["status"] == eng.RESOLVED and r["candidates"][0]["source_modification_id"] == 107555


def test_mild_hybrid_is_never_replaced_by_a_non_hybrid():
    mhev = obs("electrification", "mhev", "stored", ev.EXACT_VIN, 90, group="stored")
    r = volvo_engine([mhev], candidates=[c for c in volvo_candidates() if c["source_modification_id"] != 117609]).identify(VOLVO)
    assert r["status"] == eng.CATALOGUE_GAP and not r["candidates"]
    assert r["message"].startswith("Автомобіль розпізнано, але")


def test_awd_excludes_fwd():
    fwd = volvo_candidates()[0] | {"source_modification_id": 1, "attributes": volvo_candidates()[0]["attributes"][:-1]
                                   + [{"attribute_type": "DriveType", "display_value": "Привод на передние колеса"}]}
    primary, _, excluded = resolver.resolve(ev.merge([obs("drive", "AWD")]), [fwd])
    assert not primary and excluded[0]["excluded_by"] == ["drive"]


def test_missing_catalogue_value_never_excludes():
    bare = volvo_candidates()[0] | {"attributes": []}
    primary, _, excluded = resolver.resolve(ev.merge([obs("drive", "AWD"), obs("fuel", "petrol")]), [bare])
    assert primary and not excluded


# --- outages, not found, invalid, timeouts -------------------------------------------
def test_invalid_vin():
    assert daf_engine().identify("ABC")["status"] == eng.INVALID


def test_not_found_when_no_source_knows_the_vin():
    e = eng.Engine([FakeProvider("a", status=NO_DATA), FakeProvider("b", status=NO_DATA)], FakeCatalogue([]))
    r = e.identify(DAF)
    assert r["status"] == eng.NOT_FOUND and r["message"].startswith("Вибачте")


def test_outage_is_not_reported_as_not_found():
    e = eng.Engine([FakeProvider("a", status=UNAVAILABLE), FakeProvider("b", error=OSError("down"))], FakeCatalogue([]))
    assert e.identify(DAF)["status"] == eng.UNAVAILABLE_STATUS


def test_provider_timeout_is_bounded():
    import time
    slow = FakeProvider("slow", delay=2.0)
    t = time.perf_counter()
    r = eng.Engine([slow], FakeCatalogue([]), timeout=0.2).identify(DAF)
    assert time.perf_counter() - t < 1.5 and r["providers"]["slow"]["error"] == "timeout"


def test_catalogue_outage():
    rows, positional = astra_daf_rows()
    observations, kept, _, _ = astra.analyse(vinmod.validate(DAF), rows, positional)
    e = eng.Engine([FakeProvider("astra", observations, kept)], FakeCatalogue(daf_candidates(), fail=True))
    assert e.identify(DAF)["status"] == eng.UNAVAILABLE_STATUS


def test_repeat_request_is_identical():
    e = daf_engine()
    a, b = e.identify(DAF), e.identify(DAF)
    assert [c["source_modification_id"] for c in a["candidates"]] == [c["source_modification_id"] for c in b["candidates"]]


# --- hybrid levels (B5 MHEV vs T8 plug-in; CI regression of 1.0) ---------------------
def _xc60(mid, name, kw, engine="Бензиновый двигатель", fuel="бензин"):
    from fixtures import attrs
    return {"kind": "passenger", "manufacturer_id": 120, "manufacturer": "VOLVO", "model_id": 37773,
            "model": "XC60 II (246)", "model_interval": "03.2017 - ", "source_modification_id": mid,
            "modification": name, "construction_interval": "03.2017 - ",
            "attributes": attrs(power_kw=f"{kw} kW", cc="1969 ccm", fuel=engine, fueltype=fuel,
                                drive="Привод на все колеса")}


XC60 = [_xc60(1, "2.0 T5 AWD", 184), _xc60(2, "2.0 T8 Hybrid AWD", 300, "Бензиновый двигатель/электродвигатель",
                                         "Бензин/электричество"),
        _xc60(3, "2.0 B5 Mild-Hybrid AWD", 184, "Бензиновый двигатель/электродвигатель", "Бензин/электричество")]


def test_mild_hybrid_vin_excludes_plugin_t8_and_t5():
    facts = ev.merge([obs("electrification", "mhev", reliability=70), obs("power_kw", 184.0, reliability=60)])
    primary, _, excluded = resolver.resolve(facts, XC60)
    assert [c["source_modification_id"] for c in primary] == [3]
    reasons = {c["source_modification_id"]: c["excluded_by"] for c in excluded}
    assert "electrification" in reasons[2] and "electrification" in reasons[1]


def test_mild_hybrid_power_is_compared_as_engine_power():
    facts = ev.merge([obs("electrification", "mhev", reliability=70), obs("power_kw", 145.0, reliability=60)])
    primary, _, excluded = resolver.resolve(facts, XC60)
    assert not primary and "power_kw" in {f for c in excluded for f in c["excluded_by"]}


def test_plugin_system_power_is_not_compared_with_engine_power():
    facts = ev.merge([obs("electrification", "phev", reliability=70), obs("power_kw", 235.0, reliability=60)])
    primary, _, _ = resolver.resolve(facts, XC60)
    assert [c["source_modification_id"] for c in primary] == [2]


def test_non_hybrid_vin_power_excludes_t8():
    facts = ev.merge([obs("electrification", "none", reliability=70), obs("power_kw", 184.0, reliability=60)])
    primary, _, _ = resolver.resolve(facts, XC60)
    assert [c["source_modification_id"] for c in primary] == [1]
