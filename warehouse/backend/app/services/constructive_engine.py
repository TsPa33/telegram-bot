"""CarPot Universal Constructive Engine.

Technical profile + Master Catalogue version + rules version -> constructive catalogue.
Works on its own: no Oracle, Plan.parts, Aleto, VIN API, OEM, price, database or network. Conditions, placements and
identities are data in ``app/data/constructive/v1``; nothing is inferred from a part name at run time.

States of a type:
  included   necessary and sufficient conditions are true: the part is there by construction;
  unknown    a fact is missing, or the facts allow the part but do not prove it; never counted as coverage;
  excluded   a necessary condition is false.
A type without a rule is never applied. External sources may only add evidence (``evidence``), they cannot remove a part.

  python -m app.services.constructive_engine PROFILE.json OUT_DIR [--evidence EVIDENCE.json]
"""
import argparse
import csv
from collections import Counter
from functools import lru_cache
import io
import json
from pathlib import Path

from app.services.canonical_base import digest
from app.services.master_parts_preview import evaluate, place

VERSION = "carpot.constructive-engine.v1.0"
FORMAT = "carpot.constructive.catalogue.v1"
DATA = Path(__file__).resolve().parents[1] / "data" / "constructive" / "v1"
FILES = ("types", "rules", "conditions", "facts", "identities", "constraints", "assemblies", "duplicate_decisions")
KITS = ("service_kit",)
DOCUMENTED = ("vehicle_record", "reference_profile", "regulation")
NESTED = ("axles", "counts", "flags", "positions", "door_features", "hinges_per_door", "side_doors")


class ProfileError(ValueError):
    """The profile uses an unknown fact, an impossible value or contradicts itself."""


@lru_cache(maxsize=1)
def master():
    """Versioned Master Catalogue with integrity checks; loaded once, read only."""
    raw = {n: json.loads((DATA / f"{n}.json").read_text(encoding="utf-8")) for n in FILES}
    m = dict(facts=raw["facts"], conditions=raw["conditions"]["conditions"], constraints=raw["constraints"],
             assemblies=raw["assemblies"]["assemblies"], prd={int(k): v for k, v in raw["identities"]["prd"].items()},
             resolve={i["id"]: i["resolves_to"] for i in raw["identities"]["identities"]},
             records=raw["types"]["types"],
             types={t["id"]: t for t in raw["types"]["types"] if t["status"] not in ("synonym", "duplicate")},
             rules={r["type_id"]: r for r in raw["rules"]["rules"]},
             version=dict(master_catalogue=raw["types"]["version"], rules=raw["rules"]["version"],
                          data_sha256=digest({n: raw[n] for n in FILES})))
    accepted = {i for i, t in m["types"].items() if t["status"] == "accepted"}
    if accepted != set(m["rules"]) or len(raw["rules"]["rules"]) != len(m["rules"]):
        raise ValueError("every accepted type needs exactly one rule")
    if set(m["resolve"].values()) - set(m["types"]):
        raise ValueError("identity resolves to an unknown type")
    for r in m["rules"].values():
        if {r["requires"], r["present"] or r["requires"]} - set(m["conditions"]):
            raise ValueError("rule uses an unknown condition: " + r["type_id"])
    return m


def _paths(profile):
    """Every stated fact as a dotted path; None is an explicit unknown and is skipped."""
    for key, value in profile.items():
        if value is None:
            continue
        if key == "axles":
            for i, axle in enumerate(value, 1):
                for k, v in axle.items():
                    if k == "per_side":
                        yield from ((f"axles.{i}.per_side.{p}", n) for p, n in (v or {}).items() if n is not None)
                    elif v is not None:
                        yield f"axles.{i}.{k}", v
        elif isinstance(value, dict):
            yield from ((f"{key}.{k}", v) for k, v in value.items() if v is not None)
        else:
            yield key, value


def validate(profile, evidence=None):
    """Closed vocabulary, types, ranges, contradictions and evidence for every stated fact."""
    m = master(); spec = m["facts"]; errors = []
    doors = spec["side_doors"]; integer = lambda v, lo, hi: type(v) is int and lo <= v <= hi
    texts = lambda v: isinstance(v, list) and all(isinstance(x, str) and x for x in v) and len(v) == len(set(v))
    for key, value in profile.items():
        if key not in spec["enums"] and key not in spec["integers"] and key not in NESTED:
            errors.append(f"unknown fact {key}")
        elif value is None:
            continue
        elif key in spec["enums"] and (not isinstance(value, str) or value not in spec["enums"][key]["values"]):
            errors.append(f"{key}: value {value!r} is not allowed")
        elif key in spec["integers"] and not integer(value, spec["integers"][key]["min"], spec["integers"][key]["max"]):
            errors.append(f"{key}: value {value!r} is out of range")
        elif key == "side_doors" and not (texts(value) and set(value) <= set(doors)):
            errors.append("side_doors: invalid doors")
        elif key in ("axles", "side_doors") or key not in NESTED:
            if key == "axles" and not (isinstance(value, list) and 1 <= len(value) <= 12 and all(isinstance(a, dict) for a in value)):
                errors.append("axles: expected 1 to 12 axles")
        elif not isinstance(value, dict):
            errors.append(f"{key}: expected an object")
        else:
            names = dict(flags=spec["flags"], counts=spec["counts"], positions=spec["positions"], door_features=spec["door_features"], hinges_per_door=doors)[key]
            for k, v in value.items():
                if k not in names:
                    errors.append(f"unknown fact {key}.{k}")
                elif v is None:
                    continue
                elif key == "flags" and type(v) is not bool or key == "counts" and not integer(v, 0, 128) or key == "hinges_per_door" and not integer(v, 1, 8) \
                        or key in ("positions", "door_features") and not texts(v):
                    errors.append(f"{key}.{k}: invalid value {v!r}")
    if not errors:
        for i, axle in enumerate(profile.get("axles") or [], 1):
            for k, v in axle.items():
                if k == "per_side":
                    if not isinstance(v, dict):
                        errors.append(f"axles.{i}.per_side: expected an object"); continue
                    errors += [f"axles.{i}.per_side.{p}: invalid" for p, n in v.items() if p not in spec["axle_per_side"] or n is not None and not integer(n, 1, 16)]
                elif k in spec["axle_integers"]:
                    errors += [] if v is None or integer(v, 1, 2) else [f"axles.{i}.{k}: invalid"]
                elif k not in spec["axle_features"]:
                    errors.append(f"unknown fact axles.{i}.{k}")
                elif v is not None and type(v) is not bool:
                    errors.append(f"axles.{i}.{k}: expected true, false or null")
            errors += [f"axles.{i}: {a} and {b}: {why}" for a, b, why in m["constraints"]["axle_exclusive"] if axle.get(a) and axle.get(b)]
            errors += [f"axles.{i}: {a} needs {b}" for a, b in m["constraints"]["axle_requires"] if axle.get(a) and axle.get(b) is False]
        has = set(profile.get("side_doors") or ())
        for k, v in (profile.get("door_features") or {}).items():
            if v is not None and profile.get("side_doors") is not None and not set(v) <= has:
                errors.append(f"door_features.{k}: door outside side_doors")
        for c in m["constraints"]["profile_conflicts"]:
            if evaluate(c["when"], profile, m["conditions"])[0] is True:
                errors.append(f"{c['id']}: {c['message']}")
        driven = [a.get("driven") for a in profile.get("axles") or []]
        if driven and None not in driven and (not any(driven) or profile.get("drive") == "awd" and sum(driven) < 2
                                              or profile.get("drive") == "fwd" and (not driven[0] or any(driven[1:]))
                                              or profile.get("drive") == "rwd" and driven[0]):
            errors.append("drive contradicts driven axles")
        if evidence is not None:
            for path, _ in _paths(profile):
                e = fact_evidence(path, evidence)
                if not e or e.get("level") not in spec["evidence_levels"] or not e.get("source"):
                    errors.append(f"fact without evidence: {path}")
    if errors:
        raise ProfileError("; ".join(errors))


def fact_evidence(path, evidence):
    """The most specific evidence entry covering a fact path ('axles.1' covers 'axles.1.abs')."""
    parts = path.split(".")
    for n in range(len(parts), 0, -1):
        if ".".join(parts[:n]) in evidence:
            return evidence[".".join(parts[:n])]
    return evidence.get("*")


def _reason(code, name, atoms):
    return dict(code=code, condition=name, facts=atoms)


def _levels(paths, evidence):
    """Evidence levels behind a claim, so a claim resting on general model knowledge stays visible."""
    return sorted({e["level"] for e in (fact_evidence(p, evidence) for p in paths) if e})


def _atom_paths(atoms):
    for a in atoms:
        if "*" in a["fact"]:
            # An axle condition is decided by the axles where the feature is present, or by all of them if it is absent.
            hit = [i for i, v in enumerate(a["actual"], 1) if v is True] or range(1, len(a["actual"]) + 1)
            yield from (a["fact"].replace("*", str(i)) for i in hit)
        else:
            yield a["fact"]


def _place_paths(spec, profile):
    """Facts a quantity rests on."""
    if not spec or spec["type"] in ("one", "fixed"):
        return []
    if spec["type"] in ("count", "known"):
        return [spec["fact"]]
    if spec["type"] == "rear_closure":
        return ["rear_closure"]
    if spec["type"] in ("doors", "hinges"):
        return ["door_features." + spec["feature"]] if spec.get("feature") else ["side_doors"]
    out = []
    for i, a in enumerate(profile.get("axles") or [], 1):
        if a.get(spec["feature"]):
            out.append(f"axles.{i}.{spec['feature']}")
            if spec["split"] == "wheel":
                out.append(f"axles.{i}.wheel_count_per_side")
            elif isinstance(spec.get("per_side"), str):
                out.append(f"axles.{i}.per_side.{spec['per_side']}")
    return out


def generate(profile, *, identity=None, evidence=None, source_evidence=()):
    """Deterministic constructive catalogue. ``source_evidence``: [{source, source_id | type_id, ...}], additive only."""
    validate(profile, evidence)
    m = master(); ev = evidence or {"*": {"level": "given", "source": "profile"}}
    cons = m["constraints"]; truck = profile.get("kind") == "heavy_truck"
    replaced = {r["type_id"]: r["by"] for r in cons["replaced_for_heavy_truck"]} if truck else {}
    included, unknown, excluded = [], [], []
    for tid, rule in m["rules"].items():
        t = m["types"][tid]
        row = dict(type_id=tid, name_uk=t["name"], category=t["category"], subcategory=t["subcategory"], kind=t["kind"])
        need, why = evaluate(m["conditions"][rule["requires"]], profile, m["conditions"])
        if need is False:
            code = "replaced_by_type" if tid in replaced else "requirement_false"
            excluded.append(dict(row, reason=dict(_reason(code, rule["requires"], why), **({"replaced_by": replaced[tid]} if tid in replaced else {}))))
            continue
        if need is None:
            unknown.append(dict(row, reason=_reason("requirement_unknown", rule["requires"], why), clarify=sorted({a["fact"] for a in why})))
            continue
        if rule["present"] is None:
            unknown.append(dict(row, reason=_reason("presence_not_derivable", rule["requires"], why), clarify=["presence"]))
            continue
        there, why2 = evaluate(m["conditions"][rule["present"]], profile, m["conditions"])
        if there is not True:
            # A false sufficient condition does not prove absence: the type stays undetermined.
            code = "presence_unknown" if there is None else "presence_not_proven"
            unknown.append(dict(row, reason=_reason(code, rule["present"], why2), clarify=sorted({a["fact"] for a in why2})))
            continue
        positions, missing, known = place(rule["placement"], profile)
        if not positions and not missing:
            excluded.append(dict(row, reason=dict(_reason("no_place_in_profile", rule["present"], why2), placement=rule["placement"])))
            continue
        atoms = why + [a for a in why2 if a not in why]
        included.append(dict(row, positions=positions, quantity=len(positions) if positions and not missing else None,
                             position_missing=missing, known_locations=known if missing else [],
                             reason=_reason("constructive", rule["present"], atoms), fact_evidence=_levels(_atom_paths(atoms), ev),
                             quantity_evidence=_levels(_place_paths(rule["placement"], profile), ev) if positions and not missing else [],
                             state="constructive", source_evidence=[]))
    warnings = _constraints(included, excluded, cons)
    _sources(included, unknown, excluded, source_evidence, m, warnings, replaced)
    for rows in (included, unknown, excluded):
        rows.sort(key=lambda r: (r["category"], r["subcategory"], r["name_uk"], r["type_id"]))
    state = {r["type_id"]: s for s, rows in (("included", included), ("unknown", unknown), ("excluded", excluded)) for r in rows}
    assemblies = [dict(id=a["id"], title=a["title"], assembly_type_ids=[x for x in a["assembly_type_ids"] if state[x] == "included"],
                       components=[dict(c, state=state.get(c["type_id"], "no_type")) for c in a["components"]])
                  for a in m["assemblies"] if any(state[x] == "included" for x in a["assembly_type_ids"])]
    deferred = [dict(type_id=t["id"], name_uk=t["name"], category=t["category"], status=t["status"], reason=t["reason"]) for t in m["types"].values() if t["status"] == "review"]
    body = dict(format=FORMAT, engine=VERSION, **{"version": m["version"]}, identity=identity or {}, profile=profile, profile_evidence=evidence or {},
                included=included, unknown=unknown, excluded=excluded, deferred=sorted(deferred, key=lambda r: (r["category"], r["name_uk"], r["type_id"])),
                assemblies=assemblies, unknown_facts=_unknown_facts(unknown, included), warnings=warnings)
    body["counts"] = counts(body)
    body["content_sha256"] = digest(body)
    return body


def _constraints(included, excluded, cons):
    ids = {r["type_id"] for r in included}; gone = {r["type_id"] for r in excluded}; out = []
    for c in cons["exclusive"]:
        both = [i for i in c["ids"] if i in ids]
        if len(both) > 1:
            raise ProfileError(f"mutually exclusive types {both}: {c['reason']}")
    for c in cons["depends"]:
        if c["type_id"] in ids and c["on"] in gone:
            raise ProfileError(f"type {c['type_id']} needs excluded {c['on']}: {c['reason']}")
        if c["type_id"] in ids and c["on"] not in ids:
            out.append(dict(code="dependency_undetermined", type_id=c["type_id"], on=c["on"], reason=c["reason"]))
    return out


def _sources(included, unknown, excluded, source_evidence, m, warnings, replaced):
    """External evidence confirms or adds; it never removes. A conflict is reported, not resolved silently."""
    found = {}
    for e in source_evidence:
        tid = m["resolve"].get(e.get("type_id")) if e.get("type_id") else m["prd"].get(e.get("source_id"))
        tid = replaced.get(tid, tid)
        if not e.get("source") or tid is None or m["types"][tid]["status"] != "accepted":
            warnings.append(dict(code="source_without_accepted_type", source=e.get("source"), source_id=e.get("source_id"), type_id=tid)); continue
        item = {k: e[k] for k in ("source", "source_id", "level") if e.get(k) is not None}
        if item not in found.setdefault(tid, []):
            found[tid].append(item)
    order = lambda v: sorted(v, key=lambda e: json.dumps(e, sort_keys=True))
    for r in included:
        if r["type_id"] in found:
            r.update(state="confirmed", source_evidence=order(found[r["type_id"]]))
    for r in [r for r in unknown if r["type_id"] in found]:
        unknown.remove(r)
        included.append(dict({k: r[k] for k in ("type_id", "name_uk", "category", "subcategory", "kind")}, positions=[], quantity=None,
                             position_missing=["placement_not_determined"], known_locations=[], quantity_evidence=[], reason=dict(code="added_by_source", condition=r["reason"]["condition"], facts=r["reason"]["facts"]),
                             fact_evidence=[], state="confirmed", source_evidence=order(found[r["type_id"]])))
    for r in excluded:
        if r["type_id"] in found:
            warnings.append(dict(code="source_conflicts_with_profile", type_id=r["type_id"], name_uk=r["name_uk"], condition=r["reason"]["condition"], source_evidence=order(found[r["type_id"]])))


def _unknown_facts(unknown, included):
    """Which single facts unlock the most types: the list to ask the owner or a VIN source about."""
    c = Counter(f for r in unknown for f in r["clarify"] if f != "presence")
    q = Counter(f for r in included for f in r["position_missing"] if f not in ("placement_rule", "placement_not_determined"))
    return [dict(fact=f, types_undetermined=c[f], quantities_missing=q[f]) for f in sorted(set(c) | set(q), key=lambda f: (-c[f], -q[f], f))]


def counts(c):
    inc = c["included"]; parts = [r for r in inc if r["kind"] not in KITS]
    by_source = [r for r in parts if r["reason"]["code"] == "added_by_source"]; weak = [r for r in parts if set(r["fact_evidence"]) - set(DOCUMENTED)]
    return dict(confirmed_by_source=sum(r["state"] == "confirmed" for r in inc), constructive=sum(r["state"] == "constructive" for r in inc),
                included_types=len(inc), included_parts=len(parts), included_service_kits=len(inc) - len(parts),
                included_on_documented_facts=len(parts) - len(weak) - len(by_source), included_by_source_only=len(by_source), included_on_unverified_facts=len(weak),
                parts_with_quantity=sum(r["quantity"] is not None for r in parts), physical_positions=sum(len(r["positions"]) for r in parts),
                unknown=len(c["unknown"]), unknown_by_reason=dict(sorted(Counter(r["reason"]["code"] for r in c["unknown"]).items())),
                excluded=len(c["excluded"]), deferred_review=len(c["deferred"]))


def validate_catalogue(c):
    """Integrity of a published catalogue: hash, states, unique physical places, reasons, known IDs."""
    errors = []; m = master()
    if c.get("format") != FORMAT:
        errors.append("unsupported format")
    if digest({k: v for k, v in c.items() if k != "content_sha256"}) != c.get("content_sha256"):
        errors.append("content hash mismatch")
    seen = [r["type_id"] for k in ("included", "unknown", "excluded") for r in c[k]]
    if sorted(seen) != sorted(m["rules"]):
        errors.append("every accepted type must appear exactly once")
    for r in (r for k in ("included", "unknown", "excluded") for r in c[k]):
        if not r.get("reason", {}).get("code") or not r["reason"].get("condition") or not r["reason"].get("facts"):
            errors.append("missing reason: " + r["type_id"])
    for r in c["included"]:
        if len(r["positions"]) != len(set(r["positions"])) or r["quantity"] is not None and (r["quantity"] != len(r["positions"]) or not r["positions"]):
            errors.append("invalid positions: " + r["type_id"])
        if r["state"] == "constructive" and m["rules"][r["type_id"]]["present"] is None:
            errors.append("included without a sufficient condition: " + r["type_id"])
    if c["counts"] != counts(c):
        errors.append("counts mismatch")
    return errors


def to_csv(c):
    """Flat table for people: one line per type with the reason in words of facts."""
    out = io.StringIO(); w = csv.writer(out, lineterminator="\n")
    w.writerow(["Стан", "Категорія", "Підкатегорія", "Тип", "Вид", "Кількість", "Позиції", "Бракує фактів", "Підстава", "Умова", "Факти", "Рівень доказів", "ID"])
    for state in ("included", "unknown", "excluded"):
        for r in c[state]:
            facts = "; ".join(f"{a['fact']}={json.dumps(a['actual'], ensure_ascii=False)}" for a in r["reason"]["facts"])
            w.writerow([r.get("state", state), r["category"], r["subcategory"], r["name_uk"], r["kind"], r.get("quantity") if r.get("quantity") is not None else "", " ".join(r.get("positions", [])),
                        "; ".join(r.get("clarify") or r.get("position_missing") or []), r["reason"]["code"], r["reason"]["condition"], facts, "; ".join(r.get("fact_evidence", [])), r["type_id"]])
    return out.getvalue()


def main(argv=None):
    p = argparse.ArgumentParser(description="Конструктивний каталог автомобіля з технічного профілю")
    p.add_argument("profile", type=Path, help="JSON: {id, identity, profile, evidence}"); p.add_argument("out", type=Path)
    p.add_argument("--evidence", type=Path, help="JSON-список доказів джерел; вони лише доповнюють каталог")
    a = p.parse_args(argv)
    doc = json.loads(a.profile.read_text(encoding="utf-8-sig"))
    c = generate(doc["profile"], identity=doc.get("identity"), evidence=doc.get("evidence"), source_evidence=json.loads(a.evidence.read_text(encoding="utf-8-sig")) if a.evidence else ())
    errors = validate_catalogue(c)
    if errors:
        raise SystemExit("\n".join(errors))
    a.out.mkdir(parents=True, exist_ok=True); name = doc.get("id") or a.profile.stem
    (a.out / f"{name}.json").write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    (a.out / f"{name}.csv").write_text(to_csv(c), encoding="utf-8-sig", newline="\n")
    print(json.dumps(dict(id=name, content_sha256=c["content_sha256"], **c["counts"]), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
