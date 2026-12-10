"""Stage B: CarPot's own stored evidence of an exact VIN, as observations.

Reuses the existing readers (``vin_management.local_decode``: shared factory
packages, saved PartsBond reports, workspace imports, saved Plan.Parts identities)
instead of a second cache. Reading stored data never calls a provider and never
goes through the paid guard. Workspace scoping is the one of those readers.
"""
from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz

# legacy vehicle field -> (field, parser)
_MAP = {
    "manufacturer": ("manufacturer", lambda v: str(v).strip().upper()),
    "model": ("model", lambda v: str(v).strip()),
    "year": ("year", lambda v: int(v) if str(v).isdigit() and 1886 <= int(v) <= 2100 else None),
    "engine_code": ("engine_code", lambda v: nz.engine_code(v, designated=True)),
    "engine_displacement_l": ("displacement_cc", lambda v: nz.displacement_cc(v, "l")),
    "engine_displacement_cc": ("displacement_cc", lambda v: nz.displacement_cc(v, "cc")),
    "engine_power_kw": ("power_kw", lambda v: nz.power_kw(v, "kw")),
    "engine_power_hp": ("power_kw", lambda v: nz.power_kw(v, "hp")),
    "fuel_type": ("fuel", nz.fuel),
    "electrification": ("electrification", nz.electrification),
    "drive_type": ("drive", nz.drive),
    "transmission": ("transmission", nz.transmission),
}
# Source label of the legacy decoded dict -> (evidence type, reliability)
_TRUST = {"factory": (ev.FACTORY_VIN, 90), "partsbond": (ev.FACTORY_VIN, 88), "workspace_import": (ev.EXACT_VIN, 75),
          "saved_answer": (ev.EXACT_VIN, 75)}


def observations(decoded):
    """Observations from a legacy decoded dict of stored data (pure)."""
    if not decoded or not decoded.get("live_data_received") and not decoded.get("cached"):
        return []
    kind, reliability = _TRUST.get(decoded.get("cache_source") or "", (ev.EXACT_VIN, 70))
    source = "carpot:" + (decoded.get("cache_source") or decoded.get("source") or "stored")
    out = []
    for key, value in (decoded.get("vehicle") or {}).items():
        if key not in _MAP or value in (None, ""):
            continue
        field, parse = _MAP[key]
        try:
            parsed = parse(value)
        except (TypeError, ValueError):
            parsed = None
        if parsed not in (None, ""):
            precision = None
            if field == "displacement_cc":
                precision = nz.cc_precision(parsed, str(value) + (" l" if key == "engine_displacement_l" else ""))
            out.append(ev.Observation(field, parsed, source, kind, reliability, group=source, raw=str(value)[:120],
                                      precision=precision, observed_at=str(decoded.get("observed_at") or "")))
        if field == "model" and parsed:
            out.append(ev.Observation("model_family", nz.model_family(parsed), source, kind, reliability, group=source,
                                      raw=str(value)[:120]))
    return out


def read(db, who, vin):
    """(observations, legacy decoded dict, direct Oracle identities) from stored data of this VIN."""
    from app.services.vin_management import local_decode
    decoded = local_decode(db, who, vin)
    identities = decoded.get("plan_parts_identities") or []
    return observations(decoded), decoded, identities
