"""Workspace-bound offline VIN evidence. No provider calls, paid receipts or vehicles."""
import csv
import hashlib
import io
import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from zipfile import ZipFile

from sqlalchemy import select, text
from app.models import Account
from app.models.vin_evidence import VinEvidenceSnapshot
from app.services.vin_fields import PRIMARY, EXTRA, IMPORTANT, PRIMARY_KEYS, CATALOGUE_KEYS, present
from app.services.vin_normalize import normalize, ukrainian, validate_consistency

SOURCE = "client_vin_import"
VERSION = "v1"
VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
BASE_FILES = {"CHECKPOINT.md", "vin_registry.json", "vin_registry.csv",
              "raw/nhtsa/vpic_full.json", "raw/nhtsa/vpic_summary.csv", "raw/nhtsa/errors.json"}
PLAN_FILE = re.compile(r"raw/plan_parts/([A-HJ-NPR-Z0-9]{17})\.json")


class ImportError(ValueError):
    """Messages intentionally contain no VIN or raw provider material."""


def require(ok, reason):
    if not ok:
        raise ImportError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def provider(workspace):
    return "vi1_" + hashlib.sha256(workspace.encode()).hexdigest()[:36]


def report(row, observed_at):
    vin = row.get("VIN")
    require(isinstance(vin, str) and VIN.fullmatch(vin), "invalid VIN")
    require(str(row.get("ErrorCode")) == "0", "NHTSA error")
    incoming = {target: str(row[key]).strip() for key, target in PRIMARY.items()
                if present(row.get(key)) and len(str(row[key])) <= 200}
    for key in ("year", "engine_displacement_l", "engine_power_kw", "engine_power_hp"):
        if incoming.get(key) in ("0", "0.0"):
            incoming.pop(key, None)
    year = incoming.get("year", "")
    require(incoming.get("manufacturer") and incoming.get("model") and
            year.isdigit() and 1886 <= int(year) <= 2100, "incomplete identity")
    # EngineModel is not automatically an exact EngineCode. Recognise only complete Volvo
    # codes in this import; partial descriptions remain in the engine field.
    if (incoming["manufacturer"].casefold() == "volvo" and
            re.fullmatch(r"B[0-9]{4}T[0-9]{1,3}", incoming.get("engine", ""))):
        incoming.setdefault("engine_code", incoming["engine"])
    vehicle = normalize(incoming)
    vehicle["year"] = int(year)
    additional = {key: {"label": label, "value": ukrainian(key, row[src]), "source": "NHTSA vPIC"}
                  for src, (key, label) in EXTRA.items()
                  if present(row.get(src)) and len(str(row[src])) <= 200}
    missing = sorted(k for k in IMPORTANT if not present(vehicle.get(k)))
    return dict(vin=vin, source="NHTSA vPIC", vehicle=vehicle, additional=additional,
                field_sources={k: "NHTSA vPIC" for k in vehicle},
                available_fields=list(vehicle), provider_contributions={"NHTSA vPIC": sorted(vehicle)},
                conflicts={}, consistency_issues=validate_consistency(vehicle), diagnostics={},
                requires_review=True, observed_at=observed_at, live_data_received=True,
                missing_fields=missing, provider_status={"NHTSA vPIC": "saved"},
                counts=dict(received_useful=len(vehicle)+len(additional),
                            catalogue_useful=sum(k in CATALOGUE_KEYS for k in vehicle)+len(additional),
                            undefined_important=len(missing),
                            undefined_supported=sum(not present(vehicle.get(k)) for k in PRIMARY_KEYS),
                            conflicting=0),
                cached=True, message="Перевірте збережені характеристики. Невизначені поля можна уточнити.")


def prepare_archive(path, *, expected_count=20, plan_parts_approved=False):
    """Check manifest and original records before any database operation."""
    with ZipFile(path) as archive:
        entries = archive.infolist()
        names = {i.filename for i in entries}
        require(len(names) == len(entries) and len(names) <= 40, "duplicate/extra archive entries")
        require(sum(i.file_size for i in entries) <= 10_000_000, "archive too large")
        require("SHA256SUMS.txt" in names and BASE_FILES <= names, "missing archive files")
        require(all(n == "SHA256SUMS.txt" or n in BASE_FILES or PLAN_FILE.fullmatch(n)
                    for n in names), "unexpected archive member")
        contents = {n: archive.read(n) for n in names}
    manifest = {}
    for line in contents["SHA256SUMS.txt"].decode("utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        require(match is not None, "invalid manifest")
        sha, name = match.groups()
        require(name not in manifest, "duplicate manifest entry")
        manifest[name] = sha
    require(set(manifest) == names - {"SHA256SUMS.txt"}, "manifest coverage mismatch")
    require(all(hashlib.sha256(contents[n]).hexdigest() == sha for n, sha in manifest.items()),
            "archive checksum mismatch")

    def load(n):
        return json.loads(contents[n].decode("utf-8-sig"))

    def indexed(rows):
        require(isinstance(rows, list) and len(rows) == expected_count, "incorrect row count")
        require(all(isinstance(r, dict) and isinstance(r.get("VIN"), str)
                    and VIN.fullmatch(r["VIN"]) for r in rows), "invalid registry VIN")
        result = {r["VIN"]: r for r in rows}
        require(len(result) == expected_count, "duplicate VIN")
        return result

    def csv_rows(name):
        return indexed(list(csv.DictReader(io.StringIO(contents[name].decode("utf-8-sig")))))

    raw = indexed(load("raw/nhtsa/vpic_full.json"))
    registry = indexed(load("vin_registry.json"))
    registry_csv = csv_rows("vin_registry.csv")
    summary = csv_rows("raw/nhtsa/vpic_summary.csv")
    require(load("raw/nhtsa/errors.json") == [], "NHTSA batch contains errors")
    require(raw.keys() == registry.keys() == registry_csv.keys() == summary.keys(),
            "VIN list mismatch")
    for vin, row in raw.items():
        for other in (registry[vin], registry_csv[vin], summary[vin]):
            for field in ("Make", "Model", "ModelYear", "EngineModel", "DriveType", "ErrorCode"):
                require(str(row.get(field) or "") == str(other.get(field) or ""), "source field mismatch")
    plan = {}
    for name in names:
        match = PLAN_FILE.fullmatch(name)
        if not match:
            continue
        vin = match[1]
        response = load(name)
        data = response.get("data", {})
        require(vin in raw and data.get("vin") == vin, "Plan.Parts VIN mismatch")
        require(response.get("success") is True and isinstance(data.get("vehicles"), list)
                and type(data.get("vehicle_count")) is int
                and data["vehicle_count"] == len(data["vehicles"]), "invalid Plan.Parts response")
        rows = data["vehicles"]
        rejected = len(rows) > 100 or any(r.get("aftermarket_table") != "PASSENGER_CARS"
                                         or r.get("linkage_target_type") != "P"
                                         or r.get("sub_linkage_type") != "V" for r in rows)
        identities = []
        if not rejected and plan_parts_approved:
            from app.services.plan_parts_vin import parse
            identities = parse(contents[name], vin)
            # Never use another make/model as an exact VIN identity.
            for item in identities:
                require(item["manufacturer"].casefold() == raw[vin]["Make"].casefold()
                        and re.match(r"^" + re.escape(raw[vin]["Model"]) + r"\b",
                                     item["model"], re.I), "Plan.Parts identity mismatch")
        plan[vin] = dict(sha256=manifest[name], status="rejected" if rejected else
                         ("approved" if plan_parts_approved else "rights_pending"),
                         identities=identities)
        if plan_parts_approved and not rejected:
            plan[vin]["raw"] = response

    observed = datetime.now(timezone.utc).isoformat()
    prepared = []
    for vin, row in sorted(raw.items()):
        hints = registry[vin]
        # Derived IDs are only hints for an operator. They never enter signed identity fields.
        candidate_hints = {k: hints.get(k) for k in ("normalized_model", "modification_inferred",
                           "identity_status", "oracle_candidate_ids")}
        if plan_parts_approved:
            candidate_hints["plan_parts_candidate_ids"] = hints.get("plan_parts_candidate_ids")
        evidence = dict(raw_nhtsa=row, candidates=candidate_hints, plan=plan.get(vin),
                        report=report(row, observed))
        stable = deepcopy(evidence)
        stable["report"].pop("observed_at")
        prepared.append((vin, digest(stable), evidence))
    return prepared


def lookup(db, workspace, vin):
    """Return only the requesting workspace's imported evidence; no shared fallback."""
    if not workspace:
        return None
    row = db.scalar(select(VinEvidenceSnapshot).where(
        VinEvidenceSnapshot.provider == provider(workspace),
        VinEvidenceSnapshot.source == SOURCE, VinEvidenceSnapshot.contract_version == VERSION,
        VinEvidenceSnapshot.vin == vin, VinEvidenceSnapshot.status == "validated"))
    if row is None:
        return None
    payload = row.vehicle
    require(payload.get("workspace") == workspace, "workspace mismatch")
    evidence = deepcopy(payload["evidence"])
    stable = deepcopy(evidence)
    stable["report"].pop("observed_at")
    require(evidence["report"]["vin"] == vin and digest(stable) == payload.get("sha256"),
            "stored VIN evidence failed integrity check")
    return evidence


def import_batch(db, workspace, prepared, *, apply=False):
    """Caller controls transaction. Dry run reads only; apply uses the paid VIN lock."""
    from app.services import vehicle_source
    require(isinstance(workspace, str) and len(workspace) == 36, "invalid workspace")
    if apply:
        # Acquire VIN locks in a stable order before the account row lock.
        for vin, _, _ in sorted(prepared, key=lambda item: item[0]):
            key = int(hashlib.sha256(("vin:" + vin).encode()).hexdigest()[:15], 16)
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    query = select(Account).where(Account.id == workspace, Account.workspace_account_id.is_(None),
                                  Account.is_active.is_(True))
    require(db.scalar(query.with_for_update() if apply else query) is not None,
            "active owner workspace not found")
    counts = dict(new=0, unchanged=0, existing_factory=0, conflicts=0, read_back=0)
    for vin, sha, evidence in prepared:
        if vehicle_source.find(db, vin):
            counts["existing_factory"] += 1
        existing = lookup(db, workspace, vin)
        if existing is not None:
            stable = deepcopy(existing)
            stable["report"].pop("observed_at")
            if digest(stable) != sha:
                counts["conflicts"] += 1
                continue
            counts["unchanged"] += 1
        else:
            counts["new"] += 1
            if apply:
                db.add(VinEvidenceSnapshot(provider=provider(workspace), source=SOURCE,
                       contract_version=VERSION, vin=vin, status="validated",
                       vehicle=dict(workspace=workspace, sha256=sha, evidence=evidence),
                       missing=evidence["report"]["missing_fields"], logo_field_available=False))
    if apply:
        require(not counts["conflicts"], "conflicting existing evidence; transaction aborted")
        db.flush()
        for vin, sha, _ in prepared:
            saved = lookup(db, workspace, vin)
            require(saved is not None, "read-back failed")
            saved["report"].pop("observed_at")
            require(digest(saved) == sha, "read-back checksum mismatch")
            counts["read_back"] += 1
    return counts


def main():
    import argparse
    import os
    from sqlalchemy.orm import Session
    from app.db import engine
    parser = argparse.ArgumentParser(description="Offline workspace VIN import; dry-run by default")
    parser.add_argument("archive")
    parser.add_argument("--workspace")
    parser.add_argument("--validate-only", action="store_true", help="Validate the archive without connecting to a database")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-parts-approved", action="store_true")
    args = parser.parse_args()
    if args.validate_only and args.apply:
        parser.error("Validate-only cannot apply")
    if not args.validate_only:
        if not args.workspace:
            parser.error("Workspace ID is required for database operations")
        if os.getenv("WAREHOUSE_ENV") != "staging" or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging":
            parser.error("Database operations are restricted to warehouse-staging")
    if args.apply and os.getenv("CARPOT_VIN_IMPORT_STAGING_ACK") != "backup-verified":
        parser.error("Apply requires verified staging backup and CARPOT_VIN_IMPORT_STAGING_ACK=backup-verified")
    try:
        prepared = prepare_archive(args.archive, plan_parts_approved=args.plan_parts_approved)
        if args.validate_only:
            from collections import Counter
            print(json.dumps({"mode": "validate-only", "valid": len(prepared),
                              "models": dict(Counter(row["report"]["vehicle"]["model"] for _, _, row in prepared)),
                              "plan_status": dict(Counter((row.get("plan") or {}).get("status", "absent") for _, _, row in prepared))}))
            return
        with Session(engine()) as db, db.begin():
            counts = import_batch(db, args.workspace, prepared, apply=args.apply)
        print(json.dumps({"mode": "apply" if args.apply else "dry-run", **counts}))
    except Exception:
        # SQL error repr can include VIN/JSON parameters; never print it or a traceback.
        raise SystemExit("VIN import refused; no successful transaction reported") from None


if __name__ == "__main__":
    main()
