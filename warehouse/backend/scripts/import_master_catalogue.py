"""Validate or apply existing Master Catalogue 0.46 reference bindings on PostgreSQL."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from itertools import product
import json
import os
import re
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import database_url, is_staging
from app.db import engine
from app.models.catalogue import CatalogueState
from app.models.canonical import CanonicalAlias, CanonicalType, MasterCatalogueBinding
from app.services.canonical_rules import LEX, TYPES, norm, surface, type_record
from app.services.catalogue_import import LOCK
from app.services.master_catalogue_runtime import KEY
from app.services.universal_catalogue import prd_record
from scripts.prepare_master_catalogue import APPROVED_REUSE, read_csv, verify_inputs


# New functions with individually inspected Oracle descriptions. Each source
# ID must still pass the context, disposition and collision checks at import.
NEW_FUNCTIONS = {
    "HEADLAMP_LENS": ("Розсіювач основної фари", "Освітлення", "Переднє освітлення", 14),
    "HEADLAMP_CAP": ("Кришка основної фари", "Освітлення", "Переднє освітлення", 25),
    "ROOF_RAIL": ("Рейлінги даху", "Кузов", "Дах", 127),
    "WHEEL_BEARING": ("Підшипник маточини", "Ходова частина", "Маточини", 655),
    "WHEEL_BOLT": ("Колісний болт", "Ходова частина", "Кріплення коліс", 2070),
    "TOW_HOOK_COVER": ("Заглушка буксирувального гака", "Кузов", "Бампери", 21),
    "AMBIENT_TEMP_SENSOR": ("Датчик температури зовнішнього повітря", "Охолодження", "Кліматична система", 2054),
    "EVAP_PURGE_VALVE": ("Клапан адсорбера", "Силовий агрегат", "Паливна система", 29),
}


# Master categories are function groups. Preserve each source subcategory,
# independently of any vehicle-specific application of its types.
MASTER_CATEGORIES = {
    "BODY": "Кузов", "BRAKE": "Гальмівна система", "CABIN": "Салон",
    "CLUTCH": "Зчеплення", "COOL": "Охолодження", "DRIVE": "Привід",
    "ELEC": "Електрика", "ENG": "Двигун", "EV": "Електропривід",
    "EXH": "Випускна система", "FAST": "Кріплення", "FUEL": "Паливна система",
    "GLASS": "Скло та склоочисники", "HVAC": "Кліматична система",
    "INTAKE": "Система впуску", "LIGHT": "Освітлення", "LUB": "Система змащення",
    "MEDIA": "Мультимедіа", "PNEU": "Пневматична система", "SAFE": "Безпека",
    "STEER": "Кермове управління", "SUSP": "Підвіска",
    "TRAIL": "Причіпна техніка", "TRANS": "Трансмісія", "WHEEL": "Колеса",
}
TRANSPORT_SCOPES = {"passanger_car_prd", "commercial_vehicle_prd"}
CURATED_ORIGIN = re.compile(r"curated_v[0-9]+(?:_prd)?")
CONTEXT_REASON = re.compile(r"explicit_prd_context_v[0-9]+")
UKRAINIAN_LABEL = re.compile(r"[а-яіїєґ]", re.I)
NON_UKRAINIAN_LABEL = re.compile(r"[ыэёъ]", re.I)
SYNONYM_FORMS = {
    "масляний": "оливний", "масляна": "оливна", "масляне": "оливне",
    "масляного": "оливного", "масляної": "оливної", "масляні": "оливні",
    "підшипники": "підшипник",
    "привід": "привод",
}


def function_key(name):
    phrase = surface({"title": name})["phrase"]
    return tuple(sorted(SYNONYM_FORMS.get(word, word) for word in phrase.split()))


def aleto_function_evidence(verified_source, master_ids, keys):
    """Count exact functional titles as corroboration, not as fitment."""
    matches = defaultdict(int)
    with closing(sqlite3.connect(verified_source.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        articles = source.execute(
            "SELECT c.type_id, a.original_names_json FROM article_candidates c "
            "JOIN articles a ON a.article=c.article"
        )
        for master_id, titles in articles:
            if master_id in master_ids and any(
                function_key(title) == keys[master_id] for title in json.loads(titles)
            ):
                matches[master_id] += 1
    return matches


def batch_types(source, source_types, audit, candidates, unmatched, live, aliases, already_selected):
    """Prepare independent functional types using uncontested catalogue evidence."""
    keys = {master_id: function_key(row["name"]) for master_id, row in source_types.items()}
    master_key_counts = Counter(keys.values())
    warehouse_keys = defaultdict(set)
    for target, row in TYPES.items():
        warehouse_keys[function_key(row["name"])].add(target)
    for target, row in live.items():
        warehouse_keys[function_key(row.name)].add(target)
    for phrase, rules in LEX.items():
        for rule in rules:
            warehouse_keys[function_key(phrase)].add(rule["type_id"])
    for alias in aliases:
        phrase = alias.criteria.get("phrase")
        if alias.enabled and phrase and alias.type_id:
            warehouse_keys[function_key(phrase)].add(alias.type_id)

    # A known review pair remains deferred unless already explicitly reviewed
    # as distinct, even if the two canonical spellings do not collide.
    verified_uri = (source / "review40/catalogue_review.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(verified_uri, uri=True)) as verified:
        pairs = verified.execute(
            "SELECT code_a, code_b, decision FROM review39_pair_decisions WHERE decision <> 'retain_distinct'"
        )
        disputed_codes = {code for left, right, _ in pairs for code in (left, right)}
    context_evidence = defaultdict(list)
    for product_id, ids in candidates.items():
        if len(set(ids)) != 1 or len(audit[product_id]) != 1:
            continue
        master_id = ids[0]
        row = audit[product_id][0]
        if (row["type_id"] == master_id and row["disposition"] == "candidate"
                and row["source_group"] and row["source_name"]
                and set(row["scopes"].split(";")) & TRANSPORT_SCOPES
                and (CONTEXT_REASON.fullmatch(row["reason"]) or row["reason"] == "exact_alias")):
            context_evidence[master_id].append(product_id)

    # Alias-based approval is deliberately limited to full canonical title
    # matches on classified articles. It establishes a function label only.
    aleto_ids = {
        master_id for master_id in unmatched - already_selected
        if source_types[master_id]["origin"] == "curated_v02" and master_id not in context_evidence
    }
    aleto_counts = aleto_function_evidence(source / "review40/catalogue_review.sqlite3", aleto_ids, keys)
    result = {}
    decisions = {}
    for master_id in sorted(unmatched - already_selected):
        row = source_types[master_id]
        name, code, subcategory = row["name"], row["code"], row["subcategory"]
        category = MASTER_CATEGORIES.get(row["category"])
        key = keys[master_id]
        prds = sorted(context_evidence.get(master_id, ()))
        article_count = aleto_counts.get(master_id, 0)
        if row["registry"] != "base" or not CURATED_ORIGIN.fullmatch(row["origin"]):
            decisions[master_id] = "unapproved_proposal_or_uncurated_source"
            continue
        if not category or not subcategory or not UKRAINIAN_LABEL.search(name) or NON_UKRAINIAN_LABEL.search(name):
            decisions[master_id] = "source_label_or_non_functional_category"
            continue
        # A label naming only one lateral position is not a portable base
        # function. Preserve existing IDs and wait for position evidence.
        if surface({"title": name})["side"] != "unknown":
            decisions[master_id] = "lateral_position_is_not_a_function"
            continue
        if len(key) < 2 or master_key_counts[key] != 1 or code in disputed_codes:
            decisions[master_id] = "generic_or_overlapping_function"
            continue
        record = type_record(name, category, subcategory, {
            "master_source_code": code,
            "master_source_category": row["category"],
            "master_source_subcategory": subcategory,
            "master_taxonomy_evidence": {
                "oracle_context_prd_ids": prds,
                "aleto_exact_function_titles": article_count,
            },
        })
        if warehouse_keys[key] - {record["id"]}:
            decisions[master_id] = "warehouse_alias_or_function_collision"
            continue
        if not prds and article_count < 2:
            decisions[master_id] = "functional_label_lacks_corroboration"
            continue
        result[master_id] = record
    return result, decisions


def prd_binding(product_id, audited):
    fields = {
        "assemblygroupdescription": audited["source_group"],
        "description": audited["source_name"],
        "normalizeddescription": audited["normalized_description"],
        "usagedescription": audited["usage"],
    }
    primary = prd_record({"id": product_id, **{key: value or None for key, value in fields.items()}})
    # A CSV empty field cannot distinguish Oracle null from an empty string.
    # All nonempty fields must still agree byte for byte with the audit.
    values = [(value,) if value else (None, "") for value in fields.values()]
    digests = {
        prd_record({"id": product_id, **dict(zip(fields, variant))})["source_sha"]
        for variant in product(*values)
    }
    binding = {"product_id": product_id, "source_sha": primary["source_sha"]}
    alternatives = sorted(digests - {binding["source_sha"]})
    if alternatives:
        binding["source_sha_aliases"] = alternatives
    return primary["source_key"], binding


def alias_only_extension(prior, replacement):
    """Permit checksum encodings to be added without moving an existing edge."""
    if not isinstance(prior, dict):
        return False
    def primary_refs(metadata):
        return [
            {key: value for key, value in ref.items() if key != "source_sha_aliases"}
            for ref in metadata.get("prd", [])
        ]
    return (
        {**prior, "prd": primary_refs(prior)} == {**replacement, "prd": primary_refs(replacement)}
        and all(set(old.get("source_sha_aliases", ())) <= set(new.get("source_sha_aliases", ()))
                for old, new in zip(prior["prd"], replacement["prd"]))
    )


def import_catalogue(db, reference, source, *, apply=False, decisions=None, bump_revision=True):
    if db.bind.dialect.name != "postgresql":
        raise ValueError("Warehouse PostgreSQL is required")
    if apply and (not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging"):
        raise ValueError("Apply requires warehouse-staging")
    manifest_sha = verify_inputs(source)
    if reference.execute("SELECT manifest_sha FROM warehouse_master_version").fetchall() != [(manifest_sha,)]:
        raise ValueError("Reference and package versions differ")
    has_bindings = inspect(db.connection()).has_table(MasterCatalogueBinding.__tablename__)
    if apply:
        if not has_bindings:
            raise ValueError("Apply requires the Master Catalogue bindings schema migration")
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
        db.execute(text("LOCK TABLE canonical_types, master_catalogue_bindings IN SHARE ROW EXCLUSIVE MODE"))

    published = {
        row.type_id: row for row in db.scalars(select(MasterCatalogueBinding))
    } if has_bindings else {}
    published_targets = {row.master_id: row.type_id for row in published.values()}
    live = {row.id: row for row in db.scalars(select(CanonicalType))}
    names = defaultdict(set)
    for uuid, row in TYPES.items():
        names[norm(row["name"])].add(uuid)
    for row in live.values():
        names[norm(row.name)].add(row.id)

    source_types = {row["id"]: row for row in read_csv(source, "review38/types.csv")}
    types = {key: (row["name"], row["code"]) for key, row in source_types.items()}
    if types != {row[0]: row[1:] for row in reference.execute("SELECT id, name, code FROM types")}:
        raise ValueError("Prepared reference taxonomy differs from the verified source")
    verified_contexts = {
        (row["prd_id"], row["type_id"], row["source_group"], row["source_name"], row["usage"])
        for row in read_csv(source, "master_final/prd_context_rules.csv")
    }
    reference_contexts = set(reference.execute(
        "SELECT prd_id, type_id, source_group, source_name, usage FROM warehouse_prd_decisions"
    ))
    if reference_contexts != verified_contexts:
        raise ValueError("Prepared PRD rules differ from the verified source")
    hierarchy = {row["master_id"]: row for row in read_csv(source, "review46b/hierarchy_review.csv")}
    prior_review = {
        master_id for master_id, in reference.execute(
            "SELECT id FROM review39_proposal_decisions WHERE semantic_decision IN ('attribute_review', 'manual_review')"
        )
    }
    audit = defaultdict(list)
    for row in read_csv(source, "master_final/oracle_audit.csv"):
        audit[int(row["prd_id"])].append(row)
    candidates = defaultdict(list)
    context_targets = defaultdict(set)
    for prd_id, master_id, group, label, usage in verified_contexts:
        context_targets[(int(prd_id), norm(group), norm(label), norm(usage))].add(master_id)
    for (prd_id, group, label, usage), ids in sorted(context_targets.items()):
        if len(ids) == 1 and any(
            (norm(row["source_group"]), norm(row["source_name"]), norm(row["usage"])) == (group, label, usage)
            and row["type_id"] in ids for row in audit[prd_id]
        ):
            candidates[prd_id].extend(sorted(ids))
    context_rule_count = len(verified_contexts)
    # Require exact functional labels, the reviewed hierarchy target, and at
    # least one uncontested PRD context. Taxonomy links do not grant fitment.
    supported = {
        ids[0] for product_id, ids in candidates.items()
        if len(set(ids)) == 1 and len(audit[product_id]) == 1
        and audit[product_id][0]["type_id"] == ids[0]
        and audit[product_id][0]["disposition"] == "candidate"
    }
    targets = dict(APPROVED_REUSE)
    master_names = Counter(norm(name) for name, _ in types.values())
    deferred_hierarchy = 0
    for master_id, suggestion in hierarchy.items():
        target = suggestion["warehouse_id"]
        declared = TYPES.get(target)
        if not declared or master_id not in types:
            deferred_hierarchy += 1
            continue
        name, _ = types[master_id]
        if (suggestion["status"] != "hierarchy_review_candidate"
                or master_id not in supported or master_id in prior_review
                or master_names[norm(name)] != 1
                or names[norm(name)] != {target}
                or norm(suggestion["name"]) != norm(name)
                or norm(suggestion["warehouse_category"]) != norm(declared["category"])
                or norm(suggestion["warehouse_subcategory"]) != norm(declared["subcategory"])):
            deferred_hierarchy += 1
            continue
        targets[master_id] = target

    contextual_reuse = len(targets) - len(APPROVED_REUSE)
    new_types = {}
    unmatched = {
        row["master_id"] for row in read_csv(source, "review46/crosswalk.csv")
        if row["status"] == "unmatched_name_review"
    }
    for master_id, (name, code) in types.items():
        if code not in NEW_FUNCTIONS or master_id not in unmatched or master_id in prior_review:
            continue
        expected, category, subcategory, evidence_id = NEW_FUNCTIONS[code]
        if name != expected or master_names[norm(name)] != 1:
            continue
        evidence = audit[evidence_id]
        if (len(evidence) != 1 or set(candidates.get(evidence_id, ())) - {master_id}
                or evidence[0]["type_id"] != master_id or evidence[0]["reason"] != "exact_alias"
                or evidence[0]["disposition"] != "candidate"):
            continue
        record = type_record(name, category, subcategory, {"master_source_prd": evidence_id})
        target = record["id"]
        aliases = {alias["type_id"] for alias in LEX.get(surface({"title": name})["phrase"], [])}
        if (names[norm(name)] | aliases) - {target} or target in TYPES:
            continue
        targets[master_id] = target
        new_types[target] = record
        if not candidates.get(evidence_id):
            candidates[evidence_id].append(master_id)

    latest_aliases = db.scalars(
        select(CanonicalAlias).distinct(CanonicalAlias.series_key)
        .order_by(CanonicalAlias.series_key, CanonicalAlias.revision.desc())
    )
    batch, batch_deferrals = batch_types(
        source, source_types, audit, candidates, unmatched, live, latest_aliases, set(targets),
    )
    for master_id, record in batch.items():
        target = record["id"]
        targets[master_id] = target
        new_types[target] = record

    refs = defaultdict(list)
    occupied = defaultdict(set)
    for row in live.values():
        for ref in (row.provenance or {}).get("universal_sources", []):
            occupied[ref["source_key"]].add(row.id)
        for ref in (row.provenance or {}).get(KEY, {}).get("prd", []):
            occupied[f"td1q2018:prd:{ref['product_id']}"].add(row.id)

    for publication in published.values():
        for ref in publication.prd:
            occupied[f"td1q2018:prd:{ref['product_id']}"].add(publication.type_id)

    for product_id, ids in sorted(candidates.items()):
        if len(set(ids)) != 1 or ids[0] not in targets or len(audit[product_id]) != 1:
            continue
        raw = audit[product_id][0]
        if raw["type_id"] != ids[0] or raw["disposition"] != "candidate":
            continue
        source_key, binding = prd_binding(product_id, raw)
        if occupied[source_key] - {targets[ids[0]]}:
            continue
        refs[ids[0]].append(binding)

    counts = Counter(
        types_assessed=len(types),
        context_rules_assessed=context_rule_count,
        deferred_hierarchy=deferred_hierarchy,
        provisional=len(types) - len(targets) - deferred_hierarchy,
        contextual_reuse_candidates=contextual_reuse,
        new_type_candidates=len(new_types),
    )
    eligible_types = set()
    decisions_by_id = {}
    links_to_add = []
    for master_id, target in targets.items():
        decisions_by_id[master_id] = ("review_required", "warehouse_identity_or_publication_conflict")
        declared = TYPES.get(target) or new_types.get(target)
        row = live.get(target)
        collisions = names[norm(types[master_id][0])] if master_id in types else set()
        if (not declared or master_id not in types or collisions - {target}
                or (target not in new_types and target not in collisions)
                or (master_id in published_targets and published_targets[master_id] != target)):
            counts["deferred"] += 1
            continue
        fields = ("identity_key", "name", "category", "subcategory")
        if row and any(getattr(row, key) != declared[key] for key in fields):
            counts["deferred"] += 1
            continue
        metadata = dict(manifest_sha=manifest_sha, master_id=master_id, prd=refs[master_id])
        publication = published.get(target)
        legacy = (row.provenance or {}).get(KEY) if row else None
        if publication:
            if metadata != dict(manifest_sha=publication.manifest_sha,
                                master_id=publication.master_id, prd=publication.prd):
                counts["deferred"] += 1
                continue
            counts["unchanged"] += 1
        else:
            if legacy and not alias_only_extension(legacy, metadata):
                counts["deferred"] += 1
                continue
            if target in new_types and ((row and not legacy) or
                    (master_id not in batch and not row and not refs[master_id])):
                counts["deferred"] += 1
                continue
            counts["eligible"] += 1
            if target in new_types and not row:
                counts["new_types_eligible"] += 1
            if apply:
                if not row:
                    db.add(CanonicalType(
                        id=target, provenance=declared["provenance"],
                        **{key: declared[key] for key in fields},
                    ))
                links_to_add.append(MasterCatalogueBinding(type_id=target, **metadata))
        counts["checksum_bindings"] += len(refs[master_id])
        eligible_types.add(master_id)
        decisions_by_id[master_id] = (
            "create" if target in new_types else "reuse",
            "curated_function_with_source_evidence" if master_id in batch else
            "exact_oracle_description" if target in new_types else
            "approved_exact_identity" if master_id in APPROVED_REUSE else "unique_name_hierarchy_and_prd",
        )

    if links_to_add:
        db.flush()
        db.add_all(links_to_add)
        if bump_revision:
            state = db.get(CatalogueState, 1)
            if state is None:
                raise ValueError("Warehouse catalogue migrations are required")
            state.revision += 1

    if decisions is not None:
        decisions["manifest_sha256"] = manifest_sha
        decisions["types"] = []
        for master_id, (name, code) in sorted(types.items()):
            status, reason = decisions_by_id.get(master_id, ("review_required", None))
            if reason is None:
                if master_id in batch_deferrals:
                    reason = batch_deferrals[master_id]
                elif master_names[norm(name)] > 1:
                    reason = "same_normalized_name_requires_functional_comparison"
                elif master_id in prior_review:
                    reason = "attribute_or_manual_review"
                elif master_id in hierarchy:
                    reason = "hierarchy_or_context_not_corroborated"
                elif names[norm(name)]:
                    reason = "warehouse_name_requires_semantic_resolution"
                elif master_id in supported:
                    reason = "source_context_present_functional_identity_not_established"
                else:
                    reason = "no_unique_corroborating_context_in_package"
            decisions["types"].append(dict(
                master_id=master_id, code=code, status=status, reason=reason,
                warehouse_uuid=targets.get(master_id) if master_id in eligible_types else None,
                source_category=source_types[master_id]["category"],
                source_subcategory=source_types[master_id]["subcategory"],
            ))
        binding_keys = {(ref["product_id"], master_id) for master_id in eligible_types for ref in refs[master_id]}
        context_keys = {(int(prd_id), master_id) for prd_id, master_id, *_ in verified_contexts}
        decisions["supplemental_prd"] = [
            dict(prd_id=prd_id, master_id=master_id, status="checksum_bound", evidence="exact_oracle_description")
            for prd_id, master_id in sorted(binding_keys - context_keys)
        ]
        decisions["prd"] = [
            dict(prd_id=int(prd_id), master_id=master_id, source_group=group, source_name=label, usage=usage,
                 status="checksum_bound" if (int(prd_id), master_id) in binding_keys else "review_required")
            for prd_id, master_id, group, label, usage in sorted(verified_contexts)
        ]
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("package", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--tunnel-port", type=int, help="Read-only dry-run over an existing Railway PostgreSQL SSH tunnel")
    parser.add_argument("--decisions", type=Path, help="Write per-type and per-context dry-run decisions as JSON")
    args = parser.parse_args()
    if args.decisions and args.apply:
        parser.error("--decisions is supported in read-only dry-run mode")
    target = engine()
    if args.tunnel_port is not None:
        if args.apply or not 1 <= args.tunnel_port <= 65535:
            parser.error("--tunnel-port requires a valid port and read-only mode")
        if not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging":
            parser.error("--tunnel-port requires warehouse-staging")
        url = make_url(database_url())
        target = create_engine(url.set(host="127.0.0.1", port=args.tunnel_port))
    uri = args.reference.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as reference, Session(target) as db, db.begin():
        if not args.apply:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        report = {} if args.decisions else None
        result = import_catalogue(db, reference, args.package, apply=args.apply, decisions=report)
    if args.decisions:
        with args.decisions.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
