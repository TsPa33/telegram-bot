"""CarPot Universal Constructive Engine.

Technical profile + Master Catalogue version + rules version -> constructive catalogue.
Works on its own: no Oracle, Plan.parts, Aleto, VIN API, OEM, price, database or network. Conditions, placements and
identities are data in ``app/data/constructive/v1``; nothing is inferred from a part name at run time.

States of a type:
  included      necessary and sufficient conditions are true: the part is there by construction, or a source confirmed it;
  supply_forms  an assembly made of parts that are already included; it adds no physical place;
  unknown       a fact is missing, or the facts allow the part but do not prove it; never counted as coverage;
  excluded      a necessary condition is false;
  review        a source candidate that contradicts another part or another candidate.
A type without a rule is never applied. Source evidence (``constructive_evidence``) may confirm a type or add it, never remove a
constructively proven one. Dependencies and exclusions are checked again after the evidence is applied.

A documented fact and a confirming record count only if the trusted registry (``constructive_trust``) holds them.

  python -m app.services.constructive_engine PROFILE.json OUT_DIR [--package SOURCE_PACKAGE.json ...]
"""
import argparse
import csv
from collections import Counter
from functools import lru_cache
import io
import json
from pathlib import Path

from app.services import constructive_evidence, constructive_trust
from app.services.canonical_base import digest
from app.services.master_parts_preview import evaluate, place

VERSION = "carpot.constructive-engine.1.0-rc.1"
FORMAT = "carpot.constructive.catalogue.v3"
DATA = Path(__file__).resolve().parents[1] / "data" / "constructive" / "v1"
FILES = ("types", "rules", "conditions", "facts", "identities", "constraints", "assemblies", "duplicate_decisions", "evidence_policy", "inference", "presence_basis")
KITS = ("service_kit",)
SECTIONS = ("included", "supply_forms", "unknown", "excluded", "review")
BASE = ("type_id", "name_uk", "category", "subcategory", "kind", "role", "unit")
NESTED = ("axles", "counts", "flags", "positions", "door_features", "hinges_per_door", "side_doors", "components")


class ProfileError(ValueError):
    """The profile uses an unknown fact, an impossible value or contradicts itself."""


@lru_cache(maxsize=1)
def master():
    """Versioned Master Catalogue with integrity checks; loaded once, read only."""
    raw = {n: json.loads((DATA / f"{n}.json").read_text(encoding="utf-8")) for n in FILES}
    m = dict(facts=raw["facts"], conditions=raw["conditions"]["conditions"], constraints=raw["constraints"], policy=raw["evidence_policy"], inference={r["id"]: r for r in raw["inference"]["rules"]},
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
    m["basis"] = {b["type_id"]: b for b in raw["presence_basis"]["types"]}
    if set(m["basis"]) - {i for i, r in m["rules"].items() if not r["present"]} or {b["basis"] for b in m["basis"].values()} - set(raw["presence_basis"]["bases"]):
        raise ValueError("invalid presence basis")
    m["stated"] = {i for i, r in m["rules"].items() if not r["present"] and r["role"] != "supply_form"}       # only a fact about the model or the vehicle decides these
    for r in m["rules"].values():
        if r["role"] == "supply_form" and (r["present"] or not r.get("supply_form_of") or set(r["supply_form_of"]) - accepted):
            raise ValueError("invalid supply form: " + r["type_id"])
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


def validate(profile, evidence=None, identity=None, trust=None):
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
            names = dict(flags=spec["flags"], counts=spec["counts"], positions=spec["positions"], door_features=spec["door_features"], hinges_per_door=doors, components=m["stated"])[key]
            for k, v in value.items():
                if k not in names:
                    errors.append(f"unknown fact {key}.{k}")
                elif v is None:
                    continue
                elif key in ("flags", "components") and type(v) is not bool or key == "counts" and not integer(v, 0, 128) or key == "hinges_per_door" and not integer(v, 1, 8) \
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
            trust = trust or constructive_trust.load(); who = constructive_trust.full_identity(identity, trust)
            for path, value in _paths(profile):
                e = fact_evidence(path, evidence)
                if not isinstance(e, dict) or e.get("level") not in spec["evidence_levels"] or not e.get("source"):
                    errors.append(f"fact without evidence: {path}")
                elif spec["evidence_levels"][e["level"]]["documented"]:
                    problem = constructive_trust.fact_problem(path, value, e, profile, lambda p: fact_evidence(p, evidence), who, m, trust)
                    errors += [f"{path}: {problem} ({e.get('record')})"] if problem else []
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


def _stated(tid, value):
    """Atom of a part whose presence no general rule proves: a document of the model or a statement about the vehicle does."""
    return dict(fact="components." + tid, expected=True, actual=value)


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


def generate(profile, *, identity=None, evidence=None, source_evidence=None, packages=(), trust=None):
    """Deterministic constructive catalogue. Sources are additive only.

    ``packages``: source packages; only those pinned by the trusted registry count. Without ``source_evidence`` every record of
    the trusted packages about this vehicle is used; otherwise the given items, each checked against the same packages.
    """
    trust = trust or constructive_trust.load(); who = constructive_trust.full_identity(identity, trust)
    validate(profile, evidence, who, trust)
    trusted, good, bad = constructive_trust.records(packages, trust)
    if source_evidence is None:
        source_evidence = [r for p in good if constructive_trust.applies(p, who) for r in p["records"]]
    m = master(); ev = evidence or {"*": {"level": "given", "source": "profile"}}
    cons = m["constraints"]; truck = profile.get("kind") == "heavy_truck"
    replaced = {r["type_id"]: r["by"] for r in cons["replaced_for_heavy_truck"]} if truck else {}
    included, supply, unknown, excluded, review = [], [], [], [], []
    for tid, rule in m["rules"].items():
        t = m["types"][tid]
        row = dict(type_id=tid, name_uk=t["name"], category=t["category"], subcategory=t["subcategory"], kind=t["kind"], role=rule["role"], unit=t["unit"])
        need, why = evaluate(m["conditions"][rule["requires"]], profile, m["conditions"])
        if need is False:
            code = "replaced_by_type" if tid in replaced else "requirement_false"
            excluded.append(dict(row, reason=dict(_reason(code, rule["requires"], why), **({"replaced_by": replaced[tid]} if tid in replaced else {}))))
            continue
        if need is None:
            unknown.append(dict(row, reason=_reason("requirement_unknown", rule["requires"], why), clarify=sorted({a["fact"] for a in why})))
            continue
        if rule["role"] == "supply_form":
            supply.append(dict(row, supply_form_of=rule["supply_form_of"], reason=_reason("supply_form", rule["requires"], why), confirmation=None, source_evidence=[]))
            continue
        stated = (profile.get("components") or {}).get(tid) if rule["present"] is None else None
        if stated is False:
            excluded.append(dict(row, reason=_reason("stated_absent", rule["requires"], why + [_stated(tid, False)])))
            continue
        if rule["present"] is None and stated is None:
            unknown.append(dict(row, reason=_reason("presence_not_derivable", rule["requires"], why), clarify=["presence"]))
            continue
        there, why2 = (True, [_stated(tid, True)]) if stated else evaluate(m["conditions"][rule["present"]], profile, m["conditions"])
        if there is not True:
            # A false sufficient condition does not prove absence: the type stays undetermined.
            code = "presence_unknown" if there is None else "presence_not_proven"
            unknown.append(dict(row, reason=_reason(code, rule["present"], why2), clarify=sorted({a["fact"] for a in why2})))
            continue
        positions, missing, known = place(rule["placement"], profile)
        if not positions and not missing:
            excluded.append(dict(row, reason=dict(_reason("no_place_in_profile", rule["present"] or rule["requires"], why2), placement=rule["placement"])))
            continue
        atoms = why + [a for a in why2 if a not in why]
        included.append(dict(row, positions=positions, quantity=len(positions) if positions and not missing else None,
                             position_missing=missing, known_locations=known if missing else [],
                             reason=_reason("stated_component" if stated else "constructive", rule["present"] or rule["requires"], atoms), fact_evidence=_levels(_atom_paths(atoms), ev),
                             quantity_evidence=_levels(_place_paths(rule["placement"], profile), ev) if positions and not missing else [],
                             state="constructive", confirmation=None, source_evidence=[]))
    conflicts = _conflicts(included, excluded, m)[0]
    if conflicts:                                           # the profile itself is contradictory; sources are not involved yet
        raise ProfileError("; ".join(c["message"] for c in conflicts))
    warnings = [dict(code="source_package_rejected", package=i, reason=why) for i, why in bad]; sections = (included, supply, unknown, excluded, review)
    _sources(*sections, source_evidence, who, m, warnings, replaced, trusted)
    warnings += _conflicts(included, excluded, m)[1]
    _supply(*sections)
    for rows in sections:
        rows.sort(key=lambda r: (r["category"], r["subcategory"], r["name_uk"], r["type_id"]))
    state = {r["type_id"]: s for s, rows in zip(SECTIONS, sections) for r in rows}
    assemblies = [dict(id=a["id"], title=a["title"], assembly_type_ids=[x for x in a["assembly_type_ids"] if state[x] == "included"],
                       components=[dict(c, state=state.get(c["type_id"], "no_type")) for c in a["components"]])
                  for a in m["assemblies"] if any(state[x] == "included" for x in a["assembly_type_ids"])]
    deferred = [dict(type_id=t["id"], name_uk=t["name"], category=t["category"], status=t["status"], reason=t["reason"]) for t in m["types"].values() if t["status"] == "review"]
    body = dict(format=FORMAT, engine=VERSION, **{"version": m["version"]}, identity=who, profile=profile, profile_evidence=evidence or {},
                trust=dict(registry_sha256=trust["sha256"], packages=sorted(({"id": p["id"], "version": p["version"], "sha256": p["content_sha256"]} for p in good), key=lambda p: p["id"])),
                included=included, supply_forms=supply, unknown=unknown, excluded=excluded, review=review, deferred=sorted(deferred, key=lambda r: (r["category"], r["name_uk"], r["type_id"])),
                assemblies=assemblies, unknown_facts=_unknown_facts(unknown, included), warnings=warnings)
    body["counts"] = counts(body)
    body["content_sha256"] = digest(body)
    return body


def _implied(expr, m, domains, positive=True):
    """Values a necessary condition leaves possible for single-valued facts: {fact: allowed}. Axle facts are not single-valued."""
    if "ref" in expr:
        return _implied(m["conditions"][expr["ref"]], m, domains, positive)
    if "not" in expr:
        return _implied(expr["not"], m, domains, not positive)
    if "all" in expr and positive or "any" in expr and not positive:
        out = {}
        for e in expr.get("all") or expr["any"]:
            for k, v in _implied(e, m, domains, positive).items():
                out[k] = out.get(k, v) & v
        return out
    if expr.get("fact") in domains and ("eq" in expr or "in" in expr):
        values = frozenset(expr["in"] if "in" in expr else [expr["eq"]])
        return {expr["fact"]: values if positive else domains[expr["fact"]] - values}
    return {}


def _conflicts(included, gone, m):
    """(contradictions inside the included set, dependencies that stay undetermined)."""
    ids = {r["type_id"]: r for r in included}; gone = {r["type_id"] for r in gone}; out, open_ = [], []
    for c in m["constraints"]["exclusive"]:
        both = [i for i in c["ids"] if i in ids]
        if len(both) > 1:
            out.append(dict(code="mutually_exclusive", ids=both, others=both, facts=[], message=f"mutually exclusive types {both}: {c['reason']}"))
    for c in m["constraints"]["depends"]:
        if c["type_id"] in ids and c["on"] in gone:
            out.append(dict(code="depends_on_excluded", ids=[c["type_id"]], others=[c["on"]], facts=[], message=f"type {c['type_id']} needs excluded {c['on']}: {c['reason']}"))
        elif c["type_id"] in ids and c["on"] not in ids:
            open_.append(dict(code="dependency_undetermined", type_id=c["type_id"], on=c["on"], reason=c["reason"]))
    # Candidates added by sources have necessary conditions too: together these must fit one vehicle.
    domains = {k: frozenset(v["values"]) for k, v in m["facts"]["enums"].items()}; claims = {}
    domains.update({"flags." + k: frozenset((True, False)) for k in m["facts"]["flags"]})
    for i, r in ids.items():
        if r["reason"]["code"] == "added_by_source":
            for k, v in _implied(m["conditions"][m["rules"][i]["requires"]], m, domains).items():
                claims.setdefault(k, {})[i] = v
    for k, rows in sorted(claims.items()):
        if not frozenset.intersection(*rows.values()):
            out.append(dict(code="incompatible_requirements", ids=sorted(rows), others=sorted(rows), facts=[k], message=f"candidates need different values of {k}"))
    return out, open_


def _sources(included, supply, unknown, excluded, review, source_evidence, identity, m, warnings, replaced, known):
    """Confirming evidence confirms or adds; weaker evidence is only attached. Contradicting candidates go to review."""
    sure, weak, notes = constructive_evidence.collect(source_evidence, identity, m, replaced, known)
    warnings += notes
    for r in included + supply + unknown + excluded:
        tid = r["type_id"]
        if tid in sure or tid in weak:
            r["source_evidence"] = sure.get(tid, []) + weak.get(tid, [])
    for r in included + supply:
        if r["type_id"] in sure:
            r["confirmation"] = constructive_evidence.confirmation(sure[r["type_id"]], m["policy"])
            if "state" in r:
                r["state"] = "confirmed"
    for r in [r for r in unknown if r["type_id"] in sure]:
        unknown.remove(r)
        included.append(dict({k: r[k] for k in BASE}, positions=[], quantity=None, position_missing=["placement_not_determined"], known_locations=[], quantity_evidence=[], fact_evidence=[],
                             reason=dict(code="added_by_source", condition=r["reason"]["condition"], facts=r["reason"]["facts"]), state="confirmed",
                             confirmation=constructive_evidence.confirmation(sure[r["type_id"]], m["policy"]), source_evidence=r["source_evidence"]))
    for r in excluded:
        if r["type_id"] in sure:
            warnings.append(dict(code="source_conflicts_with_profile", type_id=r["type_id"], name_uk=r["name_uk"], condition=r["reason"]["condition"], source_evidence=sure[r["type_id"]]))
    moved = True
    while moved:                                            # moving one candidate may break another one that depends on it
        moved = False
        for c in _conflicts(included, excluded + review, m)[0]:
            for r in [r for r in included if r["type_id"] in c["ids"] and r["reason"]["code"] == "added_by_source"]:
                included.remove(r); moved = True
                review.append(dict({k: r[k] for k in BASE}, source_evidence=r["source_evidence"], clarify=sorted(set(c["facts"]) | {a["fact"] for a in r["reason"]["facts"] if a["actual"] is None}) or ["presence"],
                                   reason=dict(_reason(c["code"], r["reason"]["condition"], r["reason"]["facts"]), conflict=dict(with_types=[i for i in c["others"] if i != r["type_id"]], facts=c["facts"], message=c["message"]))))


def _supply(included, supply, unknown, excluded, review):
    """An ordering form follows its components. Evidence for the form never creates a second physical part."""
    state = {r["type_id"]: s for s, rows in (("included", included), ("unknown", unknown), ("excluded", excluded), ("review", review)) for r in rows}
    for r in list(supply):
        parts = {i: state[i] for i in r["supply_form_of"]}; r["reason"]["components"] = parts
        if "excluded" in parts.values():
            supply.remove(r); excluded.append(r); r["reason"]["code"] = "component_excluded"
        elif set(parts.values()) != {"included"} and not r["confirmation"]:
            supply.remove(r); unknown.append(r); r["reason"]["code"] = "component_undetermined"
            r["clarify"] = sorted({f for u in unknown + review if u["type_id"] in parts for f in u.get("clarify", [])}) or ["presence"]


def _unknown_facts(unknown, included):
    """Which single facts unlock the most types: the list to ask the owner or a VIN source about."""
    c = Counter(f for r in unknown for f in r["clarify"] if f != "presence")
    q = Counter(f for r in included for f in r["position_missing"] if f not in ("placement_rule", "placement_not_determined"))
    return [dict(fact=f, types_undetermined=c[f], quantities_missing=q[f]) for f in sorted(set(c) | set(q), key=lambda f: (-c[f], -q[f], f))]


def decided_by(tid):
    """What settles the presence of a type: universal_rule | model_profile | optional_equipment | source_record."""
    m = master(); rule = m["rules"][tid]
    if tid in m["basis"]:
        return m["basis"][tid]["basis"]
    return "universal_rule" if rule["present"] or rule["role"] == "supply_form" else "optional_equipment" if rule["role"] == "optional" else "model_profile"


def counts(c):
    inc = c["included"]; parts = [r for r in inc if r["kind"] not in KITS]
    levels = master()["facts"]["evidence_levels"]; undocumented = lambda names: any(not levels[x]["documented"] for x in names)
    by_source = [r for r in parts if r["reason"]["code"] == "added_by_source"]; weak = [r for r in parts if undocumented(r["fact_evidence"])]
    generation = [r for r in weak if all(levels[x]["documented"] or x == "generation_record" for x in r["fact_evidence"])]
    shaky = [r for r in parts if undocumented(r["fact_evidence"] + r["quantity_evidence"])]
    return dict(confirmed_by_source=sum(r["state"] == "confirmed" for r in inc), confirmed_for_vin=sum((r["confirmation"] or {}).get("scope") == "vin" for r in inc), constructive=sum(r["state"] == "constructive" for r in inc),
                included_types=len(inc), included_parts=len(parts), included_service_kits=len(inc) - len(parts),
                included_on_documented_facts=len(parts) - len(weak) - len(by_source), included_by_source_only=len(by_source), included_on_unverified_facts=len(weak), included_on_generation_facts=len(generation),
                parts_with_quantity=sum(r["quantity"] is not None for r in parts), physical_positions=sum(len(r["positions"]) for r in parts),
                positions_on_unverified_facts=sum(len(r["positions"]) for r in shaky), supply_forms=len(c["supply_forms"]), review=len(c["review"]), candidates_not_confirmed=sum(bool(r.get("source_evidence")) for r in c["unknown"]),
                unknown=len(c["unknown"]), unknown_by_reason=dict(sorted(Counter(r["reason"]["code"] for r in c["unknown"]).items())),
                excluded=len(c["excluded"]), deferred_review=len(c["deferred"]))


def validate_catalogue(c, packages=(), trust=None):
    """Integrity of a published catalogue: hash, states, unique physical places, reasons, known IDs, origin of every claim.

    The claims are checked again: facts against the registry, constructive rows against the rules, confirmations against the
    source packages. A catalogue with confirmed types therefore cannot be accepted without its packages.
    """
    errors = []; m = master(); trust = trust or constructive_trust.load(); known = constructive_trust.records(packages, trust)[0]
    if c.get("format") != FORMAT:
        errors.append("unsupported format")
    if digest({k: v for k, v in c.items() if k != "content_sha256"}) != c.get("content_sha256"):
        errors.append("content hash mismatch")
    if c.get("trust", {}).get("registry_sha256") != trust["sha256"]:
        errors.append("another trusted registry")
    try:
        validate(c["profile"], c["profile_evidence"] or None, c["identity"], trust)
    except ValueError as e:
        errors.append("profile: " + str(e))
    seen = [r["type_id"] for k in SECTIONS for r in c[k]]
    if sorted(seen) != sorted(m["rules"]):
        errors.append("every accepted type must appear exactly once")
    for r in (r for k in SECTIONS for r in c[k]):
        if not r.get("reason", {}).get("code") or not r["reason"].get("condition") or not r["reason"].get("facts"):
            errors.append("missing reason: " + r["type_id"])
    ev = c["profile_evidence"] or {"*": {"level": "given", "source": "profile"}}
    for r in c["included"]:
        rule = m["rules"].get(r["type_id"])
        if rule and r["reason"]["code"] != "added_by_source":
            holds = lambda k: evaluate(m["conditions"][rule[k]], c["profile"], m["conditions"])[0] is True
            true = holds("requires") and (holds("present") if rule["present"] else (c["profile"].get("components") or {}).get(r["type_id"]) is True)
            if not true or (r["positions"], r["position_missing"]) != place(rule["placement"], c["profile"])[:2] or r["fact_evidence"] != _levels(_atom_paths(r["reason"]["facts"]), ev):
                errors.append("the constructive claim does not follow from the profile: " + r["type_id"])
        elif rule and evaluate(m["conditions"][rule["requires"]], c["profile"], m["conditions"])[0] is False or r["reason"]["code"] == "added_by_source" and r["state"] != "confirmed":
            errors.append("a source candidate contradicts the profile or is not confirmed: " + r["type_id"])
        if len(r["positions"]) != len(set(r["positions"])) or r["quantity"] is not None and (r["quantity"] != len(r["positions"]) or not r["positions"]):
            errors.append("invalid positions: " + r["type_id"])
        if r["state"] == "confirmed" and not any(constructive_evidence.judge(constructive_evidence.original(e), c["identity"], m["policy"], known)["verdict"] == "confirms" for e in r["source_evidence"]):
            errors.append("confirmed without confirming evidence: " + r["type_id"])
    for r in (r for k in SECTIONS for r in c[k]):
        items = r.get("source_evidence") or []
        if any(constructive_evidence.judge(constructive_evidence.original(e), c["identity"], m["policy"], known) != e for e in items):
            errors.append("source evidence does not match the trusted packages: " + r["type_id"])
        sure = [e for e in items if e["verdict"] == "confirms"]
        if r.get("confirmation") != (constructive_evidence.confirmation(sure, m["policy"]) if sure and "confirmation" in r else None):
            errors.append("wrong confirmation: " + r["type_id"])
    if _conflicts(c["included"], c["excluded"], m)[0]:
        errors.append("contradicting types are included")
    if c["counts"] != counts(c):
        errors.append("counts mismatch")
    return errors


def to_csv(c):
    """Flat table for people: one line per type with the reason in words of facts."""
    out = io.StringIO(); w = csv.writer(out, lineterminator="\n")
    w.writerow(["Стан", "Категорія", "Підкатегорія", "Тип", "Вид", "Роль", "Одиниця обліку", "Кількість", "Позиції", "Бракує фактів", "Підстава", "Умова", "Факти", "Рівень доказів", "Докази джерел", "ID"])
    for state in SECTIONS:
        for r in c[state]:
            facts = "; ".join(f"{a['fact']}={json.dumps(a['actual'], ensure_ascii=False)}" for a in r["reason"]["facts"])
            w.writerow([r.get("state", state), r["category"], r["subcategory"], r["name_uk"], r["kind"], r["role"], r["unit"], r.get("quantity") if r.get("quantity") is not None else "", " ".join(r.get("positions", [])),
                        "; ".join(r.get("clarify") or r.get("position_missing") or []), r["reason"]["code"], r["reason"]["condition"], facts, "; ".join(r.get("fact_evidence", [])),
                        "; ".join(f"{e['source']}/{e['level']}/{e['scope']}: {e['verdict']}" for e in r.get("source_evidence", [])), r["type_id"]])
    return out.getvalue()


def main(argv=None):
    p = argparse.ArgumentParser(description="Конструктивний каталог автомобіля з технічного профілю")
    p.add_argument("profile", type=Path, help="JSON: {id, identity, profile, evidence}"); p.add_argument("out", type=Path)
    p.add_argument("--package", type=Path, action="append", default=[], help="джерельний пакет; діє лише закріплений у довіреному реєстрі")
    a = p.parse_args(argv)
    doc = json.loads(a.profile.read_text(encoding="utf-8-sig"))
    packages = [json.loads(x.read_text(encoding="utf-8-sig")) for x in a.package]
    c = generate(doc["profile"], identity=doc.get("identity"), evidence=doc.get("evidence"), packages=packages)
    errors = validate_catalogue(c, packages)
    if errors:
        raise SystemExit("\n".join(errors))
    a.out.mkdir(parents=True, exist_ok=True); name = doc.get("id") or a.profile.stem
    (a.out / f"{name}.json").write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    (a.out / f"{name}.csv").write_text(to_csv(c), encoding="utf-8-sig", newline="\n")
    print(json.dumps(dict(id=name, content_sha256=c["content_sha256"], **c["counts"]), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
