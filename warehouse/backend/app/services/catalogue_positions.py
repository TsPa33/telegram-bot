"""Physical positions of a catalogue type, from existing evidence only (Data Engine layer 3).

Two independent sources: the Master placement scheme applied to a reviewed construction profile, and places
stated in market titles. Anything the Master cannot derive is reported as a missing fact, never filled in.
Positions describe construction; they are not a confirmation of one vehicle's equipment.
"""
import json
import re
from types import SimpleNamespace

from app.services.canonical_rules import MASTER_TYPES
from app.services.master_parts_preview import placements, read_seed
from app.services.master_parts_reconciliation import REFERENCE_PROFILES, SEED, construction_profile

SEED_ROWS = {e["key"]: e for e in read_seed(SEED)}
KEY_BY_PRD = {pid: e["key"] for e in SEED_ROWS.values() for pid in e["prd_ids"]}
_KEYS_BY_TYPE = {}
for _key, _tid in MASTER_TYPES.items():
    _KEYS_BY_TYPE.setdefault(_tid, []).append(_key)
SIDES = {"L": "left", "R": "right"}
AXLES = {"1": "front", "2": "rear", "F": "front", "R": "rear"}


def construction_facts(profile):
    """Reviewed geometry named by the vehicle profile plus its proven fuel; None when no profile is named."""
    name = (profile or {}).get("construction_reference")
    if not name:
        return None
    found = [r for r in json.loads(REFERENCE_PROFILES.read_text(encoding="utf-8")) if r["id"] == name and r["sources"]]
    if len(found) != 1:
        raise ValueError("unknown construction reference: " + name)
    facts = construction_profile(SimpleNamespace(fuel_type=profile.get("fuel"), vin_details=None), found[0]["profile"], {})
    if len(facts.get("axles") or ()) != 2:
        raise ValueError("construction reference without two axles")
    return facts


def master_entry(source_ids, type_id):
    keys = {KEY_BY_PRD[i] for i in source_ids if i in KEY_BY_PRD} or set(_KEYS_BY_TYPE.get(type_id, ()))
    return SEED_ROWS[next(iter(keys))] if len(keys) == 1 else None


def parse_place(place):
    """Master placement key -> {position, side, unit}."""
    out = dict(position="unknown", side="unknown", mount=[], unit=None)
    axle = re.fullmatch(r"axle:([12])(?::([LR]))?(?::(?:wheel:)?(\d+))?", place)
    door = re.fullmatch(r"door:([FR])([LR])", place)
    if axle:
        out.update(position=AXLES[axle[1]], side=SIDES.get(axle[2], "unknown"))
    elif door:
        out.update(position=AXLES[door[1]], side=SIDES[door[2]])
    elif re.fullmatch(r"unit:\d+", place):
        out["unit"] = int(place[5:])
    else:
        for word in place.split(":"):
            if word in ("front", "rear"):
                out["position"] = word
            elif word in SIDES:
                out["side"] = SIDES[word]
            elif word not in ("liftgate", "lid", "tailgate", "door"):
                raise ValueError("unsupported placement: " + place)
    return out


def _covers(general, exact):
    """`general` says nothing that contradicts `exact` and is not more specific than it."""
    return (all(general[k] in ("unknown", exact[k]) for k in ("position", "side"))
            and set(general["mount"]) <= set(exact["mount"]))


def label(p):
    mount = {"upper": ("верхнє", 0), "lower": ("нижнє", 0), "inner": ("внутрішнє", 1), "outer": ("зовнішнє", 1)}
    words = [{"front": "переднє", "rear": "заднє"}.get(p["position"]), {"left": "ліве", "right": "праве"}.get(p["side"]),
             *(mount[m][0] for m in sorted(p["mount"], key=lambda m: mount[m][1]))]
    return " ".join(w for w in words if w) or ("одиночна деталь" if p["unit"] == 1 else f"місце {p['unit']}")


def positions(row, facts, observed):
    """row: primary catalogue row; observed: Aleto places [{position, side, mount, oem}] with a proven model title.

    Returns dict(positions, quantity, missing, scheme, condition, condition_unproven).
    """
    entry = master_entry([row["source_id"], *row.get("merged_source_ids", [])], row["canonical_type_id"])
    built, missing = [], []
    if entry is None:
        missing = ["no_master_placement_scheme"]
    elif facts is None:
        missing = ["no_construction_reference"]
    else:
        built, missing = placements(entry, facts)
    unproven = [m.split(":", 1)[1] for m in missing if m.startswith("applicability:")]
    result = []

    def add(place, source, codes=()):
        for cur in result:
            if cur["key"] == (place["position"], place["side"], tuple(place["mount"]), place.get("unit")):
                break
        else:
            cur = dict(key=(place["position"], place["side"], tuple(place["mount"]), place.get("unit")), position=place["position"],
                       side=place["side"], mount=list(place["mount"]), unit=place.get("unit"), evidence=[], oem=[])
            result.append(cur)
        cur["evidence"] = sorted({*cur["evidence"], source})
        cur["oem"] = sorted({*cur["oem"], *codes})

    named = {k: row[k] for k in ("position", "side") if row["placement_status"] == "stated_in_name" and row[k] != "unknown"}

    def within_name(place):
        """The name ("Rear lamp") limits every other source: a side may refine it, another axle may not."""
        if any(place[k] not in ("unknown", v) for k, v in named.items()):
            return None
        return dict(place, **named, unit=None) if named else place

    if named:
        add(dict(position=row["position"], side=row["side"], mount=row["mount"]), "source_name")
    for place in filter(None, (within_name(parse_place(p)) for p in built)):
        add(place, "master_construction")
    for o in observed:
        place = within_name(o)
        if place and (place["position"] != "unknown" or place["side"] != "unknown"):
            add(place, "market_title", [o["oem"]])
    # A general place disappears once an exact one is known; its evidence stays with the exact place.
    for general in list(result):
        exact = [p for p in result if p is not general and general["unit"] is None and p["unit"] is None
                 and _covers(general, p) and not _covers(p, general)]
        if exact:
            for p in exact:
                p["evidence"] = sorted({*p["evidence"], *({"master_construction", "source_name"} & set(general["evidence"]))})
            result.remove(general)
    if any(p["unit"] is None for p in result):
        result = [p for p in result if p["unit"] is None]
    if any(o.get("extra_row") for o in observed):
        missing = [*missing, "market_shows_third_row_unit"]
    result.sort(key=lambda p: (p["position"], p["side"], p["mount"], p["unit"] or 0))
    from_master = bool(built) and not missing and all("master_construction" in p["evidence"] for p in result)
    return dict(
        positions=[dict({k: v for k, v in p.items() if k != "key"}, label_uk=label(p)) for p in result],
        # Number of physical places, only when the Master scheme is complete. Pack sizes are never a quantity.
        quantity=len(result) if from_master and len(result) == len(built) else None,
        missing=missing, scheme=entry["placement_hint"] if entry else None,
        condition=entry["condition"] if entry else None, condition_unproven=unproven)
