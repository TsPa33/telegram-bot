"""Old algorithm (``preview`` over the v0.2 seed) against the constructive engine for one and the same vehicle."""
from app.services.constructive_engine import DATA, generate, master
from app.services.master_parts_preview import preview, read_seed, validate_profile

SEED = DATA.parents[1] / "master_parts_seed_v02.tsv"
V02_FLAGS = ("turbo", "catalyst", "dpf", "ac", "cabin_filter", "airbag", "hood", "grille", "rear_glass", "fixed_roof", "spoiler", "undertray", "trunk_strut", "foglamp", "rear_fog", "parking_sensors", "power_windows",
             "power_seat", "transfer_case", "propshaft", "liquid_cooling", "oil_cooler", "low_voltage_battery", "liquid_heater", "abs", "door_speakers", "cab_tilt")
RENAMED = {"parking_sensors": "parking_sensor", "door_speakers": "door_speaker", "cab_tilt": "tilting_cab"}


def to_v02(p):
    """The same facts in the vocabulary of v0.2; what that vocabulary cannot express is lost, as it was before."""
    flags = p.get("flags") or {}; out = {k: p[k] for k in ("kind", "body", "side_doors", "rear_closure", "hinges_per_door", "door_features", "positions") if k in p}
    out["counts"] = dict(p.get("counts") or {}); out["axles"] = [dict(a, hydraulic_brakes=a.get("hydraulic_brakes")) for a in p.get("axles") or []]
    places = out["positions"] = dict(out.get("positions") or {}); glass = (p.get("door_features") or {}).get("door_glass")
    places.update({k: places["bumper"] for k in ("bumper_cover", "bumper_carrier") if "bumper" in places})
    out["door_features"] = dict(out.get("door_features") or {}, **({"window_regulator": glass} if glass is not None else {}))
    out["powertrain"] = {"MHEV": "ICE"}.get(p.get("powertrain"), p.get("powertrain")); fuel = p.get("fuel"); out["fuel"] = "electric" if fuel == "none" else fuel
    box = p.get("gearbox"); out["transmission"] = None if box is None else "manual" if box in ("manual", "amt") else "automatic" if box in ("automatic", "dct", "cvt") else None
    f = {RENAMED.get(k, k): flags[k] for k in V02_FLAGS if flags.get(k) is not None}; known = lambda k, v: None if p.get(k) is None else p[k] in v
    f.update(hydraulic_brakes=known("brake_medium", ("hydraulic", "air_over_hydraulic")), air_brakes=known("brake_medium", ("air", "air_over_hydraulic")), timing_chain=known("timing_drive", ("chain",)),
             direct_injection=known("fuel_system", ("direct_injection", "dual_injection", "common_rail")), injection=None if p.get("fuel_system") is None else p["fuel_system"] not in ("carburettor", "none"),
             maf=known("air_metering", ("mass_air_flow",)), wheel_bolts=known("wheel_fastening", ("bolts",)), torque_converter=known("gearbox", ("automatic",)), flywheel=None if box is None else p.get("powertrain") != "BEV",
             rear_seat=None, **{"lambda": flags.get("catalyst")})
    out["flags"] = {k: v for k, v in f.items() if v is not None}
    validate_profile(out)
    return out


def compare(profile):
    """One row per v0.2 key: old result, new result and what changed."""
    old = preview(read_seed(SEED), to_v02(profile)); new = generate(profile); m = master()
    where = {r["type_id"]: (s, r) for s in ("included", "unknown", "excluded") for r in new[s]}
    by_key = {k: t for t in m["records"] for k in t.get("rule_v02", [])}; got, why = {}, {r["master_key"]: r["reasons"] for r in old["review"]}
    for p in old["positions"]:
        got.setdefault(p["master_key"], []).append(p["placement"])
    rows = []
    for entry in read_seed(SEED):
        key = entry["key"]; t = by_key[key]; before = "included" if key in got else "review" if key in why else "excluded"
        state, r = where.get(t["id"], (t["status"], {})); a, b = got.get(key, []), r.get("positions", [])
        change = "same" if before == state and set(a) == set(b) else "same_undetermined" if before == "review" and state == "unknown" else \
            "quantity_no_longer_assumed" if before == state == "included" and a and not b else "presence_no_longer_assumed" if before == "included" and state == "unknown" else \
            "included_now" if state == "included" and before != "included" else "excluded_now" if state == "excluded" and before != "excluded" else \
            "excluded_before_undetermined_now" if before == "excluded" and state == "unknown" else "not_a_constructive_type" if state in ("review", "non_constructive") else "positions_changed"
        rows.append(dict(key=key, type_id=t["id"], name_uk=t["name"], old_state=before, old_positions=a, old_missing=why.get(key, []), new_state=state, new_positions=b,
                         new_missing=r.get("position_missing") or r.get("clarify") or [], condition=(r.get("reason") or {}).get("condition"), change=change))
    return rows, old, new
