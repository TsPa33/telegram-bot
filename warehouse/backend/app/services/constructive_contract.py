"""Preview of a constructive catalogue in ``carpot.catalogue.contract.v1``. Not a publication path.

Only fields that v1 can carry honestly are filled: no source is claimed, no OEM is invented, ``source_ids`` is a PRD only
where the Master Catalogue already binds that PRD to the type. Undetermined types never enter the payload. What v1 cannot
express is listed in ``docs/CARPOT_CONSTRUCTIVE_CONTRACT_PROPOSAL.md``.
"""
import re

from app.services.canonical_base import digest
from app.services.constructive_engine import VERSION, master

CONTRACT = "carpot.catalogue.contract.v1"
SIDE = {"L": "left", "R": "right"}


def place_v1(place, axles):
    """Master place -> v1 {position, side, mount, unit}. v1 knows only front and rear: a middle axle stays unknown."""
    out = dict(position="unknown", side="unknown", mount=[], unit=None, evidence=["constructive_rule"], oem=[], label_uk=place)
    if m := re.fullmatch(r"axle:(\d+)(?::([LR]))?(?::(?:wheel:)?(\d+))?", place):
        n = int(m[1]); out["position"] = "front" if n == 1 else "rear" if n == axles else "unknown"
        out.update(side=SIDE.get(m[2], "unknown"), unit=int(m[3]) if m[3] else None)
        if out["position"] == "unknown":
            out["mount"] = [f"axle_{n}"]
    elif m := re.fullmatch(r"door:([FRS])([LR])(?::hinge:(\d+))?", place):
        out.update(position="front" if m[1] == "F" else "rear", side=SIDE[m[2]], unit=int(m[3]) if m[3] else None, mount=["sliding_door"] if m[1] == "S" else [])
    elif m := re.fullmatch(r"unit:(\d+)", place):
        out["unit"] = int(m[1])
    else:
        words = place.split(":")
        out["position"] = next((w for w in words if w in ("front", "rear")), "unknown"); out["side"] = next((SIDE[w] for w in words if w in SIDE), "unknown")
        out["mount"] = [w for w in words if w not in ("front", "rear", "L", "R", "door")]
    return out


def to_contract_v1(c):
    m = master(); axles = len(c["profile"].get("axles") or []); types = []
    for r in c["included"]:
        prd = m["types"][r["type_id"]]["prd"]; places = [place_v1(p, axles) for p in r["positions"]] if r["quantity"] is not None else []
        types.append(dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], category=r["category"], subcategory=r["subcategory"], kind="kit" if r["kind"] == "service_kit" else "part",
                          source_ids=prd[0] if len(prd) == 1 else None, merged_source_ids=prd if len(prd) > 1 else [], sources=[], source_category="",
                          placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=places, quantity=len(places) if places else None,
                          position_missing=r["position_missing"], applicability="Визначено конструктивно", unverified=bool(set(r["fact_evidence"]) - {"vehicle_record", "reference_profile", "regulation"}),
                          applicability_detail=dict(modification=dict(status="constructive", ktype=c["identity"].get("ktype"), evidence=["constructive_rule"]),
                                                    vin_configuration=dict(status="not_verified", depends_on_equipment=False, reasons=[]), blocks_receiving=False), oem=[]))
    body = dict(contract=CONTRACT, engine=VERSION, vehicle_profile=dict(c["identity"]), types=types, aliases=[], excluded=[], unresolved=[])
    body["content_sha256"] = digest(body)
    return body
