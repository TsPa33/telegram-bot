"""Where a documented claim comes from: a local registry pinned by content hash. No network, no database.

  documents   verified facts of a modification, a generation or one vehicle, each with scope, version and origin;
  packages    links and bindings exported from a source. The content travels separately; the registry pins its SHA-256.

A claim is trusted only if the registry holds the record it names and the record says the same thing about the same vehicle.
An operator may add a local registry with ``load(directory)`` or ``extend``; its content then belongs to the registry hash.
"""
from functools import lru_cache
import json
from pathlib import Path

from app.services.canonical_base import digest
from app.services.master_parts_preview import evaluate

DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "constructive" / "trust"
PACKAGE = "carpot.constructive.source-package.v1"
DOCUMENT_SCOPES = ("model", "generation", "modification", "vin")              # from the widest to the narrowest


class TrustError(ValueError):
    """The registry itself is damaged."""


def make(documents=(), packages=()):
    """Trust store: {documents: {id: document}, packages: {id: entry}, sha256}."""
    docs = {d["id"]: d for d in documents}; pins = {p["id"]: p for p in packages}
    if len(docs) != len(list(documents)) or len(pins) != len(list(packages)):
        raise TrustError("repeated identifier in the registry")
    for d in docs.values():
        if d.get("scope") not in DOCUMENT_SCOPES or not d.get("subject") or not d.get("version") or not d.get("title") or not d.get("facts"):
            raise TrustError("incomplete document: " + d["id"])
    return dict(documents=docs, packages=pins, sha256=digest([sorted((digest(d) for d in docs.values())), sorted((p["id"], p["sha256"]) for p in pins.values())]))


@lru_cache(maxsize=8)
def load(directory=DIRECTORY):
    registry = json.loads((Path(directory) / "registry.json").read_text(encoding="utf-8"))
    docs = json.loads((Path(directory) / "documents.json").read_text(encoding="utf-8"))["documents"]
    pinned = {d["id"]: d["sha256"] for d in registry["documents"]}
    if pinned != {d["id"]: digest(d) for d in docs}:
        raise TrustError("documents differ from the registry")
    return make(docs, registry["packages"])


def extend(trust, documents=(), packages=()):
    return make([*trust["documents"].values(), *documents], [*trust["packages"].values(), *packages])


def pin(package):
    """Registry entry of a package. Adding it to a registry is the act of trust."""
    return dict(id=package["id"], version=package["version"], subject=package["subject"], sha256=package["content_sha256"], records=len(package["records"]), bindings=len(package["bindings"]))


def seal(package):
    body = dict(package, format=PACKAGE)
    return dict(body, content_sha256=digest({k: v for k, v in body.items() if k != "content_sha256"}))


def package_problem(package, trust):
    """None for a package whose content is exactly what the registry pins."""
    if not isinstance(package, dict) or package.get("format") != PACKAGE or not isinstance(package.get("id"), str):
        return "not_a_source_package"
    entry = trust["packages"].get(package["id"])
    if entry is None:
        return "package_not_registered"
    return None if digest({k: v for k, v in package.items() if k != "content_sha256"}) == entry["sha256"] else "package_content_changed"


def records(packages, trust):
    """({(source, record): row} of trusted packages, trusted packages, [(id, problem)])."""
    rows, good, bad = {}, [], []
    for p in packages:
        problem = package_problem(p, trust)
        if problem:
            bad.append((p.get("id") if isinstance(p, dict) else None, problem)); continue
        good.append(p)
        for r in p["records"]:
            if rows.setdefault((r["source"], r["record"]), r) != r:
                raise TrustError("two trusted packages disagree on a record: " + r["record"])
    return rows, good, bad


def applies(document, identity):
    """A document speaks about a vehicle only if every key of its subject is stated and equal."""
    return all(identity.get(k) == v for k, v in document["subject"].items())


def full_identity(identity, trust):
    """Adds what registered modification documents say about the family, e.g. K-Type -> generation. Contradiction is an error."""
    out = dict(identity or {})
    for d in trust["documents"].values():
        if d["scope"] == "modification" and applies(d, out):
            for k, v in (d.get("belongs_to") or {}).items():
                if out.setdefault(k, v) != v:
                    raise ValueError(f"identity {k}={out[k]!r} contradicts {d['id']}")
    return out


def get_fact(profile, path):
    value = profile
    for part in path.split("."):
        if isinstance(value, list):
            value = value[int(part) - 1] if int(part) <= len(value) else None
        else:
            value = value.get(part) if isinstance(value, dict) else None
    return value


def spread(path, profile):
    """'axles.*.x' -> one path per axle; a path of an axle the vehicle does not have is dropped."""
    n = len(profile.get("axles") or [])
    paths = [path.replace("*", str(i)) for i in range(1, n + 1)] if "*" in path else [path]
    return [p for p in paths if not p.startswith("axles.") or int(p.split(".")[1]) <= n]


def premises(rule, atoms):
    return sorted({a["fact"] for a in atoms} | {v["times"][0] for v in rule["set"].values() if isinstance(v, dict)})


def inferred(rule, profile, lookup, m):
    """({path: value}, level) an inference rule proves for this profile, or ({}, None). ``lookup(path)`` gives fact evidence."""
    value, atoms = evaluate(rule["when"], profile, m["conditions"])
    if value is not True:
        return {}, None, []
    levels = m["facts"]["evidence_levels"]; used = premises(rule, atoms)
    found = [e["level"] for e in (lookup(q) for p in used for q in spread(p, profile)) if e and e.get("level") in levels] + ([rule["level"]] if rule.get("level") else [])
    out = {}
    for target, spec in rule["set"].items():
        if isinstance(spec, dict):
            count = get_fact(profile, spec["times"][0])
            if count is None:
                continue
            spec = count * spec["times"][1]
        out.update({p: spec for p in spread(target, profile)})
    return out, max(found, key=lambda x: levels[x]["rank"]) if found else "given", used


def fact_problem(path, value, e, profile, lookup, identity, m, trust):
    """None if a documented fact really follows from the record it names."""
    record = e.get("record")
    if not isinstance(record, str) or not record.strip():
        return "documented fact without a traceable record"
    if record.startswith("inference:"):
        rule = m["inference"].get(record[10:])
        if rule is None:
            return "unknown inference rule"
        proven, level, _ = inferred(rule, profile, lookup, m); levels = m["facts"]["evidence_levels"]
        if path not in proven or proven[path] != value:
            return "the inference rule does not prove this fact"
        return None if levels[e["level"]]["rank"] >= levels[level]["rank"] else "the fact is shown stronger than its premises"
    d = trust["documents"].get(record)
    if d is None:
        return "the record is not in the trusted registry"
    if not applies(d, identity):
        return "the record belongs to another vehicle"
    if d["level"] != e["level"]:
        return "the record has another evidence level"
    return None if path in d["facts"] and d["facts"][path] == value else "the record does not state this value"
