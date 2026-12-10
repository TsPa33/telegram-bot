"""VIN Registry on the existing ``vin_evidence_snapshots`` table (no migration).

* ``provider='carpot_vin_intel'``, ``contract_version='vi1-shared'``: observations of
  public/open sources only (NHTSA vPIC: public domain; ASTRA: open government data;
  verified rules). Reusable by every workspace. Re-evaluated when a source version
  changes. A "no data" row expires after NEGATIVE_TTL (never cached forever).
* ``contract_version='vi1-w-<12 hex of workspace>'``: the user's choices and answers
  of ONE workspace with their history. Never read by another workspace and never
  turned into a rule for other vehicles.
"""
import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

PROVIDER = "carpot_vin_intel"
SHARED = "vi1-shared"
NEGATIVE_TTL = timedelta(days=7)
PUBLIC_SOURCES = ("nhtsa_vpic_local", "astra_tas_targa", "vin_rules", "nhtsa_wmi_registry", "remote")


def workspace_version(workspace_id):
    return "vi1-w-" + hashlib.sha256(str(workspace_id).encode()).hexdigest()[:12]


def _row(db, vin, version):
    from app.models.vin_evidence import VinEvidenceSnapshot as S
    return db.scalar(select(S).where(S.provider == PROVIDER, S.vin == vin, S.contract_version == version))


def read_shared(db, vin, source_versions):
    """Stored public observations if still valid for the current source versions."""
    row = _row(db, vin, SHARED)
    if not row:
        return None
    data = row.vehicle or {}
    if data.get("source_versions") != source_versions:
        return None                                        # sources changed: re-evaluate
    observed = row.observed_at if row.observed_at.tzinfo else row.observed_at.replace(tzinfo=timezone.utc)
    if row.status == "no_data" and datetime.now(timezone.utc) - observed > NEGATIVE_TTL:
        return None
    return data


def save_shared(db, vin, observations, source_versions, status):
    from app.models.vin_evidence import VinEvidenceSnapshot as S
    public = [o for o in observations if o.get("source") in PUBLIC_SOURCES or str(o.get("source", "")).startswith("rule:")]
    data = {"source_versions": source_versions, "observations": public}
    row = _row(db, vin, SHARED)
    if row:
        row.vehicle, row.status, row.observed_at = data, status, datetime.now(timezone.utc)
    else:
        db.add(S(provider=PROVIDER, vin=vin, contract_version=SHARED, source="vin_intelligence", status=status,
                 vehicle=data, missing=[], logo_field_available=False))
    db.flush()


def read_selection(db, vin, workspace_id):
    row = _row(db, vin, workspace_version(workspace_id))
    return dict(row.vehicle) if row else None


def save_selection(db, vin, workspace_id, actor_id, *, selection, answers, facts, reason):
    """Record one workspace's choice with its basis; earlier choices stay in history."""
    from app.models.vin_evidence import VinEvidenceSnapshot as S
    version = workspace_version(workspace_id)
    entry = {"at": datetime.now(timezone.utc).isoformat(), "actor_id": actor_id, "selection": selection,
             "answers": answers, "facts": facts, "reason": reason}
    row = _row(db, vin, version)
    if row:
        history = list((row.vehicle or {}).get("history", []))[-49:]
        row.vehicle = {**entry, "history": history + [entry]}
        row.observed_at = datetime.now(timezone.utc)
    else:
        db.add(S(provider=PROVIDER, vin=vin, contract_version=version, source="user_selection", status="selected",
                 vehicle={**entry, "history": [entry]}, missing=[], logo_field_available=False))
    db.flush()
