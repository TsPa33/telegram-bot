"""Regression (issue #634 addendum): Volvo XC90 II B4204T27, Oracle 107555, must not be
rejected because a decoder states the nominal 2000 cc while Oracle states 1969 ccm.
Genuinely different engines stay excluded."""
import pytest

from app.services import vin_resolution as resolution
from app.services import vin_resolution_policy as policy

# Attributes of Oracle passanger_cars 107555 as read (read-only) from the catalogue.
ORACLE_107555 = [("ConstructionInterval", "09.2014 - "), ("Power", "235 kW"), ("Power", "320 PS"),
                 ("Capacity_Tax", "0 ccm"), ("Capacity_Technical", "1969 ccm"), ("Capacity", "2 l"),
                 ("NumberOfCylinders", "4"), ("EngineType", "Бензиновый двигатель"), ("BodyType", "универсал"),
                 ("DriveType", "Привод на все колеса"), ("FuelType", "бензин"), ("EngineCode", "B 4204 T27")]


def candidate(attributes=ORACLE_107555, modification="2.0 T6 AWD", code=None):
    rows = [{"attribute_type": a, "display_value": v} for a, v in attributes]
    if code:
        rows = [r for r in rows if r["attribute_type"] != "EngineCode"] + [
            {"attribute_type": "EngineCode", "display_value": code}]
    specs = policy.source_specs(rows)
    specs["manufacturer"] = {"volvo": "VOLVO"}
    return {"model": "XC90 II (256)", "model_period": (2014, None), "variant_period": (2014, None),
            "specs": specs, "modification": modification}


def evidence(**fields):
    base = {"manufacturer": "VOLVO", "model": "XC90", "year": "2016", "engine_code": "B4204T27",
            "drive_type": "AWD", "fuel_type": "Gasoline"}
    base.update(fields)
    return {f: {"value": policy.normalized(f, v), "reported": v} for f, v in base.items() if v is not None}


@pytest.mark.parametrize("reported", ["2000", "2000 cc", "2", "2.0", "2.0 l", "1969", "1969 ccm", "1.969"])
def test_107555_is_not_rejected_for_rounded_displacement(reported):
    ev = evidence(engine_displacement_l=reported)
    assert policy.compare(ev, candidate())["engine_displacement_l"] == "compatible"
    assert resolution._eligible(ev, candidate())


@pytest.mark.parametrize("reported", ["1984", "1984 cc", "1.984", "1598", "1.6", "2500", "2.5", "3000"])
def test_really_different_displacement_is_still_excluded(reported):
    ev = evidence(engine_displacement_l=reported)
    assert policy.compare(ev, candidate())["engine_displacement_l"] == "mismatch"
    assert not resolution._eligible(ev, candidate())


def test_exact_values_keep_exact_precision():
    # 1990 is precise to 10 cc: it is not a rounded 2.0 l and does not match 1969.
    assert policy.compare(evidence(engine_displacement_l="1990"), candidate())["engine_displacement_l"] == "mismatch"


def test_different_engine_code_is_excluded_even_with_same_power_and_volume():
    ev = evidence(engine_displacement_l="2000")
    assert policy.compare(ev, candidate(code="B 4204 T23"))["engine_code"] == "mismatch"
    assert not resolution._eligible(ev, candidate(code="B 4204 T23"))


def test_engine_code_spacing_is_normalized():
    assert policy.compare(evidence(), candidate())["engine_code"] == "compatible"


def test_power_in_hp_matches_kw_with_rounding():
    ev = evidence(engine_power_kw="316 hp")
    assert policy.compare(ev, candidate())["engine_power_kw"] == "compatible"


def test_power_mismatch_still_excludes_non_hybrid():
    ev = evidence(engine_power_kw="187 kW")
    assert policy.compare(ev, candidate())["engine_power_kw"] == "mismatch"


def test_legacy_power_comparison_is_unchanged_for_hybrids():
    """The legacy contract excludes T8 (300 kW system) for a 235 kW VIN (test_release_stabilization).
    Hybrid levels are handled by the VIN Intelligence resolver, not by this legacy policy."""
    hybrid = [a for a in ORACLE_107555 if a[0] != "Power"] + [("Power", "300 kW")]
    ev = evidence(engine_power_kw="235 kW")
    assert policy.compare(ev, candidate(hybrid, modification="2.0 T8 Twin Engine AWD"))["engine_power_kw"] == "mismatch"


def test_drive_and_year():
    assert policy.compare(evidence(), candidate())["drive_type"] == "compatible"
    assert policy.compare(evidence(drive_type="FWD"), candidate())["drive_type"] == "mismatch"
    assert policy.compare(evidence(year="2016"), candidate())["year"] == "compatible"
    assert policy.compare(evidence(year="2012"), candidate())["year"] == "mismatch"
