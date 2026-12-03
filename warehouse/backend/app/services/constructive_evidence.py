"""Source evidence: closed schema, allowed levels, origin and scope.

An item proves something about a type only if its source is registered, its level is allowed for that source, its scope is the
vehicle or the modification described by the catalogue, and a trusted source package holds exactly this record. Everything weaker is kept as support:
visible next to the type, never coverage. The policy is data: ``app/data/constructive/v1/evidence_policy.json``.
"""
import json


def _subject_problem(item, identity, keys):
    subject = item.get("subject")
    if not isinstance(subject, dict) or not subject:
        return "subject_missing"
    if set(subject) - set(keys):
        return "subject_key_not_allowed"
    if any(isinstance(v, bool) or not isinstance(v, (str, int)) or v == "" for v in subject.values()):
        return "subject_invalid"
    known = [k for k in subject if identity.get(k) is not None]
    if any(identity[k] != subject[k] for k in known):
        return "subject_mismatch"
    return None if known else "subject_not_in_identity"


CLAIM = ("source", "level", "scope", "subject", "record", "type_id", "source_id")


def assess(item, identity, policy, known):
    """(verdict, reason): ``confirms`` | ``supports`` | ``rejected``. ``known``: records of trusted packages by (source, record)."""
    if not isinstance(item, dict):
        return "rejected", "not_an_object"
    if set(item) - set(policy["fields"]):
        return "rejected", "unknown_field"
    for key in ("source", "level", "scope", "record"):
        if not isinstance(item.get(key), str) or not item[key].strip():
            return "rejected", "missing_" + key
    if ("type_id" in item) == ("source_id" in item):
        return "rejected", "exactly_one_of_type_id_and_source_id"
    if "type_id" in item and not isinstance(item["type_id"], str):
        return "rejected", "type_id_invalid"
    source = policy["sources"].get(item["source"])
    if source is None:
        return "rejected", "unknown_source"
    if item["level"] not in source["levels"]:
        return "rejected", "level_not_allowed_for_source"
    scopes = policy["scopes"]                                                   # from the widest to the narrowest
    if item["scope"] not in scopes:
        return "rejected", "unknown_scope"
    if scopes.index(item["scope"]) > scopes.index(source["max_scope"]):
        return "rejected", "scope_exceeds_source"
    if "source_id" in item and (type(item["source_id"]) is not int or not source["prd_space"]):
        return "rejected", "source_id_outside_prd_space"
    keys = policy["subject_keys"].get(item["scope"])
    problem = _subject_problem(item, identity, keys) if keys else None
    if problem in ("subject_mismatch", "subject_key_not_allowed", "subject_invalid"):
        return "rejected", problem
    if not policy["levels"][item["level"]]["confirms"]:
        return "supports", "level_does_not_confirm"
    if item["scope"] not in policy["confirming_scopes"]:
        return "supports", "scope_does_not_confirm"
    if problem:
        return "supports", problem
    row = known.get((item["source"], item["record"]))
    if row is None:
        return "rejected", "record_not_in_a_trusted_package"
    if any(row.get(k) != item.get(k) for k in CLAIM):
        return "rejected", "record_differs_from_the_trusted_package"
    return "confirms", "confirmed_for_" + item["scope"]


def judge(item, identity, policy, known):
    """The item with its verdict, reason and origin."""
    verdict, reason = assess(item, identity, policy, known)
    row = known.get((item.get("source"), item.get("record"))) if isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ("source", "record")) else None
    return dict(item if isinstance(item, dict) else {}, verdict=verdict, verdict_reason=reason, origin="trusted_package" if row and all(row.get(k) == item.get(k) for k in CLAIM) else "not_verified")


def original(kept):
    return {k: v for k, v in kept.items() if k not in ("verdict", "verdict_reason", "origin")}


def collect(items, identity, m, replaced, known):
    """(confirming, supporting, warnings): evidence per accepted type; each kept item carries its verdict and reason."""
    sure, weak, warnings = {}, {}, []
    for item in items:
        verdict, reason = assess(item, identity, m["policy"], known)
        if verdict == "rejected":
            warnings.append(dict(code="source_evidence_rejected", reason=reason, evidence=item if isinstance(item, dict) else repr(item)))
            continue
        tid = m["resolve"].get(item["type_id"]) if "type_id" in item else m["prd"].get(item["source_id"])
        tid = replaced.get(tid, tid)
        if tid is None or m["types"][tid]["status"] != "accepted":
            warnings.append(dict(code="source_without_accepted_type", type_id=tid, status=m["types"][tid]["status"] if tid else None, evidence=item))
            continue
        rows = (sure if verdict == "confirms" else weak).setdefault(tid, [])
        kept = judge(item, identity, m["policy"], known)
        if kept not in rows:
            rows.append(kept)
    for rows in (*sure.values(), *weak.values()):
        rows.sort(key=lambda e: json.dumps(e, sort_keys=True, ensure_ascii=False))
    return sure, weak, warnings


def confirmation(rows, policy):
    """The narrowest confirmed scope. A modification says nothing about the equipment of one VIN."""
    top = max(rows, key=lambda e: policy["scopes"].index(e["scope"]))
    return dict(scope=top["scope"], level=top["level"], vin_configuration="verified" if top["scope"] == "vin" else "not_verified")
