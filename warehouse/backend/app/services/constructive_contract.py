"""A constructive catalogue in the shape of ``carpot.catalogue.contract.v1``. A proposal for integration, not a publication path.

  to_contract_v1   the catalogue alone, v1 fields only;
  to_extended      the same payload plus optional ``constructive`` objects;
  to_integrated    the catalogue joined with the bindings of trusted source packages: canonical IDs, OEM, sources, positions.

The join adds nothing and drops nothing. OEM stay with the type the source bound them to, with their levels and conflicts, and an
OEM never decides whether a part is there. A type a source lists but construction does not prove stays in the payload as a
candidate (``unverified``). What v1 cannot express is listed in ``docs/CARPOT_CONSTRUCTIVE_CONTRACT_PROPOSAL.md``.
"""
import copy
from collections import Counter
import re

from app.services import constructive_trust
from app.services.canonical_base import digest
from app.services.constructive_engine import VERSION, _paths, decided_by, fact_evidence, master, validate_catalogue

CONTRACT = "carpot.catalogue.contract.v1"
EXTENSION = "constructive.v1"
SIDE = {"L": "left", "R": "right"}
BY_CONSTRUCTION = "Визначено конструктивно"
# v1 words of the Data Engine for a link between a type and the modification
V1_SOURCE = {"oracle": ("oracle", "oracle_modification"), "plan_parts": ("plan.parts", "plan_parts_ktype"), "aleto": ("aleto", "market_generation")}
V1_LABEL = {("oracle",): "Підтверджено Oracle", ("oracle", "plan.parts"): "Підтверджено Oracle і Plan.parts", ("plan.parts",): "Прив’язано до K-Type у Plan.parts"}
CONFLICT = "Потребує перевірки: суперечить іншій деталі"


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


def source_claim(r):
    """(sources, applicability, modification status, evidence) of v1 that the confirming evidence of a row supports."""
    sure = {e["source"] for e in r["source_evidence"] if e["verdict"] == "confirms"}; weak = {e["source"] for e in r["source_evidence"] if e["verdict"] == "supports" and e["origin"] == "trusted_package"}
    word = lambda s: V1_SOURCE.get(s, (s, s)); names = sorted(word(s)[0] for s in sure)
    status = "linked_single_source" if sure == {"plan_parts"} else "confirmed" if len(sure) > 1 else "confirmed_single_source"
    return sorted({*names, *(word(s)[0] for s in weak)}), V1_LABEL.get(tuple(names), "Підтверджено: " + ", ".join(names)), status, sorted(word(s)[1] for s in sure | weak)


def to_contract_v1(c):
    m = master(); axles = len(c["profile"].get("axles") or []); types = []
    for r in c["included"]:
        prd = m["types"][r["type_id"]]["prd"]; places = [place_v1(p, axles) for p in r["positions"]] if r["quantity"] is not None else []
        sources, label, status, evidence = source_claim(r) if r["state"] == "confirmed" else ([], BY_CONSTRUCTION, "constructive", [])
        if r["reason"]["code"] != "added_by_source":
            evidence = ["constructive_rule", *evidence]
        types.append(dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], category=r["category"], subcategory=r["subcategory"], kind="kit" if r["kind"] == "service_kit" else "part",
                          source_ids=prd[0] if len(prd) == 1 else None, merged_source_ids=prd if len(prd) > 1 else [], sources=sources, source_category="",
                          placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=places, quantity=len(places) if places else None,
                          position_missing=r["position_missing"], applicability=label, unverified=status == "linked_single_source" if r["state"] == "confirmed" else reliability(r) != "documented",
                          applicability_detail=dict(modification=dict(status=status, ktype=c["identity"].get("ktype"), evidence=evidence),
                                                    vin_configuration=dict(status="not_verified", depends_on_equipment=False if r["reason"]["code"] != "added_by_source" else None, reasons=[]), blocks_receiving=False), oem=[]))
    return _sealed(dict(contract=CONTRACT, engine=VERSION, vehicle_profile=dict(c["identity"]), types=types, aliases=[], excluded=[], unresolved=[]))


def _sealed(p):
    return dict(p, content_sha256=digest({k: v for k, v in p.items() if k != "content_sha256"}))


def _block(r, state, origin):
    """The ``constructive`` object of one type; the same keys whatever the state is."""
    part = state in ("constructive", "confirmed")
    return dict(state=state, origin=origin, proven=part, reliability=reliability(r) if part else "not_proven", role=r["role"], unit=r["unit"], decided_by=decided_by(r["type_id"]), reason=r["reason"], clarify=r.get("clarify", []),
                fact_evidence=r.get("fact_evidence", []), quantity_evidence=r.get("quantity_evidence", []), confirmation=r.get("confirmation"), source_evidence=r.get("source_evidence", []), consists_of=r.get("supply_form_of", []))


def _origin(r):
    return "source" if r["reason"]["code"] == "added_by_source" else "construction_and_source" if r["state"] == "confirmed" else "construction"


def to_extended(c):
    """The same v1 payload plus optional ``constructive`` objects. A consumer that ignores unknown keys sees plain v1."""
    p = to_contract_v1(c); m = master(); levels = m["facts"]["evidence_levels"]; by_id = {r["type_id"]: r for r in c["included"]}
    for t in p["types"]:
        r = by_id[t["canonical_type_id"]]
        t["constructive"] = _block(r, r["state"], _origin(r))
        for shown, place in zip(t["positions"], r["positions"]):
            axle = re.match(r"axle:(\d+)", place)
            shown["constructive"] = dict(place=place, axle=int(axle[1]) if axle else None)
    short = lambda r: dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], role=r["role"], unit=r["unit"], decided_by=decided_by(r["type_id"]), reason=r["reason"], clarify=r.get("clarify", []), source_evidence=r.get("source_evidence", []))
    p["extensions"] = [EXTENSION]
    p["constructive"] = dict(engine=c["engine"], versions=c["version"], trust=c["trust"], catalogue_sha256=c["content_sha256"],
                             facts=[dict(fact=k, value=v, level=e["level"], documented=levels[e["level"]]["documented"], record=e.get("record"), layer=e.get("layer"), version=e.get("version")) for k, v in _paths(c["profile"]) for e in [fact_evidence(k, c["profile_evidence"])] if e],
                             unknown_types=[short(r) for r in c["unknown"]], review_types=[short(r) for r in c["review"]],
                             supply_forms=[dict(canonical_type_id=r["type_id"], name_uk=r["name_uk"], consists_of=r["supply_form_of"]) for r in c["supply_forms"]], unknown_facts=c["unknown_facts"])
    return _sealed(p)


def _attach(places, source):
    """OEM of a source position go to a constructive place only if exactly one place fits; otherwise they stay with the type."""
    attached = 0
    for s in source:
        fit = [p for p in places if (p["position"], p["side"]) == (s["position"], s["side"]) and (not s["mount"] or s["mount"] == p["mount"]) and s["unit"] in (None, p["unit"])]
        if s["oem"] and len(fit) == 1:
            fit[0]["oem"] = sorted({*fit[0]["oem"], *s["oem"]}); fit[0]["evidence"] = [*dict.fromkeys([*fit[0]["evidence"], *s["evidence"]])]; attached += len(s["oem"])
    return attached


def to_integrated(c, packages, trust=None):
    """Constructive catalogue + source bindings, still valid v1. Refuses packages the catalogue was not generated with."""
    trust = trust or constructive_trust.load(); m = master(); _, good, bad = constructive_trust.records(packages, trust)
    used = sorted(({"id": x["id"], "version": x["version"], "sha256": x["content_sha256"]} for x in good), key=lambda x: x["id"])
    if bad or used != c["trust"]["packages"] or any(not constructive_trust.applies(x, c["identity"]) for x in good):
        raise constructive_trust.TrustError("the catalogue needs exactly the trusted packages of this vehicle")
    if errors := validate_catalogue(c, packages, trust):
        raise ValueError("; ".join(errors[:5]))
    p = to_extended(c); x = p["constructive"]; rows = {t["canonical_type_id"]: t for t in p["types"]}; state = {r["type_id"]: (s, r) for s in ("included", "supply_forms", "unknown", "excluded", "review") for r in c[s]}
    note = dict(types=0, oem=0, positions_with_oem=0, oem_position_links=0, oem_position_links_kept_on_place=0, candidates=0); owner = {}
    for b in sorted((b for x_ in good for b in x_["bindings"]), key=lambda b: b["canonical_type_id"]):
        bid = b["canonical_type_id"]; tid = m["resolve"].get(bid, bid)
        if bid in owner:
            raise constructive_trust.TrustError("two packages bind the same type: " + bid)
        kind, r = state.get(tid, (None, None)); proven = kind == "included" and tid == bid; owner[bid] = tid
        keep = dict(name_uk=b["name_uk"], category=b["category"], subcategory=b["subcategory"], applicability=b["applicability"], unverified=b["unverified"], applicability_detail=b["applicability_detail"], placement=b["placement"], positions=b["positions"], quantity=b["quantity"], position_missing=b["position_missing"])
        note["types"] += 1; note["oem"] += len(b["oem"]); links = sum(len(s["oem"]) for s in b["positions"]); note["oem_position_links"] += links; note["positions_with_oem"] += sum(bool(s["oem"]) for s in b["positions"])
        if proven:
            t = rows[tid]
            for k in ("kind", "source_ids", "merged_source_ids", "sources", "source_category", "placement", "oem"):
                t[k] = copy.deepcopy(b[k])
            d = t["applicability_detail"]
            if r["state"] == "confirmed":                   # the source speaks about the modification: its own words are kept
                t["applicability"], t["unverified"] = b["applicability"], b["unverified"]; d["modification"] = copy.deepcopy(b["applicability_detail"]["modification"])
                if r["reason"]["code"] != "added_by_source":
                    d["modification"]["evidence"] = [*d["modification"]["evidence"], "constructive_rule"]
            else:                                           # proven by construction, seen on the market of the generation
                d["modification"]["evidence"] = [*d["modification"]["evidence"], *b["applicability_detail"]["modification"]["evidence"]]
            d["vin_configuration"] = copy.deepcopy(b["applicability_detail"]["vin_configuration"])
            if t["positions"]:
                note["oem_position_links_kept_on_place"] += _attach(t["positions"], b["positions"])
            else:
                t["positions"], t["quantity"], t["position_missing"] = copy.deepcopy(b["positions"]), b["quantity"], list(b["position_missing"]); note["oem_position_links_kept_on_place"] += links
            t["constructive"].update(source_row=keep, quantity_differs=b["quantity"] is not None and r["quantity"] is not None and b["quantity"] != r["quantity"], positions_from="construction" if r["quantity"] is not None else "source" if b["positions"] else "none")
            continue
        # Listed by a source, not proven as a part of this vehicle: the accepted row stays a candidate.
        t = copy.deepcopy(b); t["unverified"] = True; t["quantity"] = None; note["candidates"] += 1; note["oem_position_links_kept_on_place"] += links
        if kind in ("review", "excluded"):
            t["applicability"] = CONFLICT; t["applicability_detail"]["modification"]["status"] = "needs_vehicle_attribute"
        if r is None:
            T = m["types"].get(tid) or dict(status="unknown_type", reason="")
            r = dict(type_id=tid, role=None, unit=None, reason=dict(code="type_" + T["status"], condition=None, facts=[], message=T["reason"])); block = dict(_block_outside(r), state="not_a_vehicle_part" if T["status"] in ("non_constructive", "rejected") else "type_in_review")
        else:
            block = _block(r, {"unknown": "candidate", "review": "conflict", "excluded": "conflict", "supply_forms": "supply_form", "included": "previous_id"}[kind], "source")
        t["constructive"] = dict(block, source_row=keep, quantity_differs=False, positions_from="source" if b["positions"] else "none")
        if tid != bid:
            t["constructive"]["resolves_to"] = tid
        p["types"].append(t)
    listed = {t["canonical_type_id"] for t in p["types"]}
    for k in ("unknown_types", "review_types", "supply_forms"):
        x[k] = [r for r in x[k] if r["canonical_type_id"] not in listed]
    p["aliases"] = [a for x_ in good for a in x_.get("aliases", [])]
    x["sources"] = [dict(id=x_["id"], version=x_["version"], sha256=x_["content_sha256"], origin=x_["origin"]) for x_ in good]; x["joined"] = note
    x["counts"] = dict(sorted(Counter(t["constructive"]["state"] for t in p["types"]).items()))
    return _sealed(p)


def _block_outside(r):
    return dict(origin="source", proven=False, reliability="not_proven", role=None, unit=None, decided_by=None, reason=r["reason"], clarify=[], fact_evidence=[], quantity_evidence=[], confirmation=None, source_evidence=[], consists_of=[])


def validate_integrated(p, c, packages, trust=None):
    """Nothing lost, nothing added: IDs, OEM with levels and conflicts, sources; and the payload is exactly what the inputs give."""
    errors = validate_extension(p); bound = {b["canonical_type_id"]: b for x in packages for b in x["bindings"]}; shown = {t["canonical_type_id"]: t for t in p["types"]}
    errors += ["lost type: " + i for i in sorted(set(bound) - set(shown))]
    for i, t in shown.items():
        b = bound.get(i)
        if t["oem"] != (b["oem"] if b else []):
            errors.append("OEM differ from the source: " + i)
        if b and (t["sources"], t["source_ids"], t["merged_source_ids"]) != (b["sources"], b["source_ids"], b["merged_source_ids"]):
            errors.append("source identity differs: " + i)
    if p != to_integrated(c, packages, trust):
        errors.append("the payload does not follow from the catalogue and the packages")
    return errors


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
    if len(ids) != len(set(ids)) or set(ids) - set(m["resolve"]) - set(m["types"]):
        errors.append("a type is repeated or is not an accepted type")
    for t in p["types"]:
        e = t.get("constructive") or {}; tid = t["canonical_type_id"]; by_rule = "constructive_rule" in t["applicability_detail"]["modification"]["evidence"]
        if e.get("state") in ("constructive", "confirmed"):
            if e["state"] == "confirmed" and not e.get("confirmation") or e.get("reason", {}).get("condition") not in m["conditions"] or not e.get("reason", {}).get("facts"):
                errors.append("unproven type: " + tid)
            if by_rule != (e.get("origin") in ("construction", "construction_and_source")) or e.get("origin") == "source" and t["applicability"] == BY_CONSTRUCTION:
                errors.append("origin of the type is misstated: " + tid)
            if e.get("positions_from", "construction") == "construction" and any("constructive" not in v for v in t["positions"]):
                errors.append("position without a physical place: " + tid)
        elif e.get("proven") is not False or not t["unverified"] or t["quantity"] is not None or by_rule or t["applicability"] == BY_CONSTRUCTION:
            errors.append("a candidate is shown as a proven part: " + tid)
    return errors
