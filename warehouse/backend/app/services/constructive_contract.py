"""Preview of a constructive catalogue in ``carpot.catalogue.contract.v1`` and of a proposed extension. Not a publication path.

Only fields that v1 can carry honestly are filled: no source is claimed, no OEM is invented, ``source_ids`` is a PRD only
where the Master Catalogue already binds that PRD to the type. Undetermined types never enter the payload. What v1 cannot
express is listed in ``docs/CARPOT_CONSTRUCTIVE_CONTRACT_PROPOSAL.md``.
"""
import re

from app.services.canonical_base import digest
from app.services.constructive_engine import VERSION, _paths, fact_evidence, master

CONTRACT = "carpot.catalogue.contract.v1"
EXTENSION = "constructive.v1"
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


def reliability(r):
    """One word for the weakest fact behind the presence of a type."""
    levels = master()["facts"]["evidence_levels"]
    if r["reason"]["code"] == "added_by_source":
        return "source"
    weak = [x for x in r["fact_evidence"] if not levels[x]["documented"]]
    return "documented" if not weak else "generation" if set(weak) == {"generation_record"} else "unverified"


def to_contract_v1(c):
    m = master(); axles = len(c["profile"].get("axles") or []); types = []
    for r in c["included"]:
        prd = m["types"][r["type_id"]]["prd"]; places = [place_v1(p, axles) for p in r["positions"]] if r["quantity"] is not None else []
        types.append(dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], category=r["category"], subcategory=r["subcategory"], kind="kit" if r["kind"] == "service_kit" else "part",
                          source_ids=prd[0] if len(prd) == 1 else None, merged_source_ids=prd if len(prd) > 1 else [], sources=[], source_category="",
                          placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=places, quantity=len(places) if places else None,
                          position_missing=r["position_missing"], applicability="Визначено конструктивно", unverified=reliability(r) not in ("documented", "source"),
                          applicability_detail=dict(modification=dict(status="constructive", ktype=c["identity"].get("ktype"), evidence=["constructive_rule"]),
                                                    vin_configuration=dict(status="not_verified", depends_on_equipment=False, reasons=[]), blocks_receiving=False), oem=[]))
    body = dict(contract=CONTRACT, engine=VERSION, vehicle_profile=dict(c["identity"]), types=types, aliases=[], excluded=[], unresolved=[])
    body["content_sha256"] = digest(body)
    return body


def to_extended(c):
    """The same v1 payload plus optional ``constructive`` objects. A consumer that ignores unknown keys sees plain v1."""
    p = to_contract_v1(c); m = master(); levels = m["facts"]["evidence_levels"]; by_id = {r["type_id"]: r for r in c["included"]}
    for t in p["types"]:
        r = by_id[t["canonical_type_id"]]
        t["constructive"] = dict(state=r["state"], origin="source" if r["reason"]["code"] == "added_by_source" else "construction", reliability=reliability(r), role=r["role"], unit=r["unit"], reason=r["reason"],
                                 fact_evidence=r["fact_evidence"], quantity_evidence=r["quantity_evidence"], confirmation=r["confirmation"], source_evidence=r["source_evidence"])
        for shown, place in zip(t["positions"], r["positions"]):
            axle = re.match(r"axle:(\d+)", place)
            shown["constructive"] = dict(place=place, axle=int(axle[1]) if axle else None)
    short = lambda r: dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], role=r["role"], unit=r["unit"], reason=r["reason"], clarify=r.get("clarify", []), source_evidence=r.get("source_evidence", []))
    p["extensions"] = [EXTENSION]
    p["constructive"] = dict(engine=c["engine"], versions=c["version"], catalogue_sha256=c["content_sha256"],
                             facts=[dict(fact=k, value=v, level=e["level"], documented=levels[e["level"]]["documented"], record=e.get("record")) for k, v in _paths(c["profile"]) for e in [fact_evidence(k, c["profile_evidence"])] if e],
                             unknown_types=[short(r) for r in c["unknown"]], review_types=[short(r) for r in c["review"]],
                             supply_forms=[dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], consists_of=r["supply_form_of"]) for r in c["supply_forms"]], unknown_facts=c["unknown_facts"])
    p["content_sha256"] = digest({k: v for k, v in p.items() if k != "content_sha256"})
    return p


def strip_extension(p):
    """The v1 payload a consumer gets when it ignores the extension."""
    out = {k: v for k, v in p.items() if k not in ("extensions", "constructive", "content_sha256")}
    out["types"] = [dict({k: v for k, v in t.items() if k != "constructive"}, positions=[{k: v for k, v in x.items() if k != "constructive"} for x in t["positions"]]) for t in p["types"]]
    out["content_sha256"] = digest(out)
    return out


def validate_extension(p):
    """Errors of the extension itself; the v1 part is checked by ``data_engine.validate_contract``."""
    m = master(); errors = []; x = p.get("constructive") or {}
    if p.get("extensions") != [EXTENSION] or not {"engine", "versions", "catalogue_sha256", "facts", "unknown_types", "review_types", "supply_forms", "unknown_facts"} <= set(x):
        return ["extension is missing or incomplete"]
    if digest({k: v for k, v in p.items() if k != "content_sha256"}) != p.get("content_sha256"):
        errors.append("content hash mismatch")
    ids = [t["canonical_type_id"] for t in p["types"] + x["unknown_types"] + x["review_types"] + x["supply_forms"]]
    if len(ids) != len(set(ids)) or set(ids) - set(m["rules"]):
        errors.append("a type is repeated or is not an accepted type")
    for t in p["types"]:
        e = t.get("constructive") or {}
        if e.get("state") == "confirmed" and not e.get("confirmation") or e.get("reason", {}).get("condition") not in m["conditions"] or not e.get("reason", {}).get("facts"):
            errors.append("unproven type: " + t["canonical_type_id"])
        if any("constructive" not in v for v in t["positions"]):
            errors.append("position without a physical place: " + t["canonical_type_id"])
    return errors
