"""READ ONLY: why the card of VOLVO XC60 donor 49 shows "2.0 T8 Hybrid AWD" while the engine field says B4204T (MHEV).

Prints the engine fields, the chosen Oracle modification and its stated attributes, the VIN provider identities (names
and ids only, never the VIN) and the history of the engine fields from the audit log (types and dates, no names).
"""
import base64, gzip, json
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from app.db import engine
from app.models import Operation, Vehicle

FIELDS = ("manufacturer", "model", "generation", "year", "engine", "engine_code", "engine_variant", "engine_displacement_l", "fuel_type",
          "drive_type", "transmission", "ktype")
SKIP = {"vin", "vin_raw", "vin_hash"}


def clean(value, depth=0):
    if isinstance(value, dict):
        return {k: clean(v, depth + 1) for k, v in value.items() if k.lower() not in SKIP and depth < 6}
    if isinstance(value, list):
        return [clean(v, depth + 1) for v in value[:40]]
    return value


out = {}
with Session(engine()) as db:
    db.execute(text("SET TRANSACTION READ ONLY"))
    v = next(v for v in db.scalars(select(Vehicle).where(Vehicle.number == 49, func.lower(Vehicle.manufacturer) == "volvo"))
             if "xc60" in v.model.lower() and not v.archived)
    out["card"] = {f: str(getattr(v, f)) if getattr(v, f) is not None else None for f in FIELDS}
    state = v.dismantling_v3 or {}
    identity = state.get("oracle_vehicle_identity") or {}
    out["oracle_identity"] = clean({k: identity.get(k) for k in ("kind", "manufacturer", "model", "modification", "source_modification_id",
                                                                    "model_id", "manufacturer_id", "source_attributes", "identity_fingerprint", "catalogue_readiness")})
    out["global_selection"] = clean({k: (state.get("global_selection") or {}).get(k) for k in ("car_id", "modification_description", "selected_at", "identity_fingerprint")})
    out["master_construction_intake"] = clean(state.get("master_construction_intake"))
    out["vin_intake"] = clean(state.get("vin_intake"))
    details = v.vin_details or {}
    out["vin_provider_identities"] = clean(details.get("provider_identities"))
    out["vin_decoded"] = clean({k: details.get(k) for k in ("engine", "engine_code", "fuel", "fuel_type", "drive", "model", "year", "modification", "source")})
    history = []
    for op in db.scalars(select(Operation).where(Operation.account_id == v.account_id, Operation.vehicle_id == v.id).order_by(Operation.created_at)):
        before, after = op.before or {}, op.after or {}
        changed = {f: [before.get(f), after.get(f)] for f in ("engine", "engine_code", "fuel_type", "drive_type", "transmission", "model", "year")
                   if before.get(f) != after.get(f) and (f in before or f in after)}
        identity_after = ((after.get("dismantling_v3") or {}).get("oracle_vehicle_identity") or {}).get("modification")
        if changed or identity_after or "vin" in op.type or "catalogue" in op.type or "selection" in op.type:
            history.append(dict(at=op.created_at.isoformat(timespec="seconds"), type=op.type, changed=changed, modification_after=identity_after,
                                actor_role=(after.get("actor_identity") or {}).get("role")))
    out["history"] = history[-60:]
print("AUDIT64:" + base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False, default=str).encode())).decode())
