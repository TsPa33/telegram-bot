"""Canonical Mapping Engine side of the Master Catalogue: proposals -> change batch -> diff -> approve -> apply -> rollback.

Nothing here writes canonical_types or any workspace table. An applied batch writes active rows into
recognition_catalogue_overlay (synonyms, OEM links, attribute refinements, new types, duplicate merges) that readers may
consult; rollback deactivates exactly the rows of that batch and re-activates the values they superseded. A row a later batch superseded is not reverted: a
rollback_conflict proposal is created for a person to resolve.
"""
from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import select

from app.models.recognition import (RecognitionCatalogueOverlay as Overlay, RecognitionChangeBatch as Batch,
                                    RecognitionProposal as Proposal, RecognitionResult)
from app.recognition import audit, equivalents
from app.recognition.engine import ENGINE_VERSION

OVERLAY_KIND = {"new_type": "type", "synonym": "synonym", "attribute": "attribute", "oem_link": "oem_link",
                "merge_duplicates": "equivalence", "rule": "rule"}
MIN_SUPPORT = dict(new_type=3, oem_link=2, synonym=3)


def now():
    return datetime.now(timezone.utc)


def _upsert_proposal(db, kind, key, payload, evidence, support, actor, job_id=None):
    p = db.execute(select(Proposal).where(Proposal.kind == kind, Proposal.key == key)).scalar_one_or_none()
    if p:
        if p.state == "proposed":
            p.payload, p.evidence, p.support = payload, evidence, support
        return p, False
    p = Proposal(id=str(uuid.uuid4()), kind=kind, key=key[:200], payload=payload, evidence=evidence, support=support, state="proposed",
                 job_id=job_id, created_by=actor, created_at=now())
    db.add(p)
    return p, True


def generate(db, version_key, *, actor="recognition-worker", job_id=None, limit=None):
    """Proposals from stored results of one algorithm version. Support counts distinct titles, never copies."""
    rows = db.execute(select(RecognitionResult.type_status, RecognitionResult.type_name, RecognitionResult.oem_key,
                             RecognitionResult.oem_status, RecognitionResult.title, RecognitionResult.result).where(
        RecognitionResult.version_key == version_key)).all()
    new_types = defaultdict(set)
    oem_links = defaultdict(lambda: defaultdict(set))
    for status, name, oem_key, oem_status, title, res in rows:
        t = res.get("type") or {}
        if t.get("proposed_type") and t.get("kind") != "consumable":
            new_types[t["proposed_type"]].add(res["evidence"]["phrase_key"])
        if status in ("VERIFIED", "HIGH_CONFIDENCE") and name and oem_key and oem_status in ("VERIFIED", "HIGH_CONFIDENCE"):
            oem_links[oem_key][equivalents.canonical(name)].add(res["evidence"]["phrase_key"])
    created = Counter()
    for name, phrases in sorted(new_types.items()):
        if len(phrases) >= MIN_SUPPORT["new_type"]:
            _, new = _upsert_proposal(db, "new_type", "type:" + name, dict(name=name, note="function without a Master type"),
                                      dict(examples=sorted(phrases)[:10]), len(phrases), actor, job_id)
            created["new_type"] += new
    for oem_key, types in sorted(oem_links.items()):
        if len(types) != 1:
            continue    # an OEM naming two functions is a conflict, never a link
        (name, phrases), = types.items()
        if len(phrases) >= MIN_SUPPORT["oem_link"]:
            _, new = _upsert_proposal(db, "oem_link", f"{oem_key}->{name}", dict(oem_key=oem_key, type_name=name, fitment="not established"),
                                      dict(examples=sorted(phrases)[:10]), len(phrases), actor, job_id)
            created["oem_link"] += new
    for group in equivalents.load()[1]:
        _, new = _upsert_proposal(db, "merge_duplicates", "merge:" + "|".join(group), dict(names=group, keep=group[0]),
                                  dict(source="type_equivalents_v1"), 0, actor, job_id)
        created["merge_duplicates"] += new
    audit.record(db, category="decision", operation="proposals.generate", entity_type="recognition_proposals", entity_id=version_key,
                 actor_id=actor, actor_type="SYSTEM" if actor == "recognition-worker" else "USER", new=dict(created), job_id=job_id,
                 algorithm_version=ENGINE_VERSION)
    return dict(created)


def decide(db, proposal, verdict, *, actor, role="", reason=""):
    if proposal.state != "proposed":
        raise ValueError(f"proposal is {proposal.state}")
    old = proposal.state
    proposal.state = "approved" if verdict == "approve" else "rejected"
    proposal.decided_by, proposal.decided_at, proposal.reason = actor, now(), reason
    audit.record(db, category="admin_action", operation="proposal." + verdict, entity_type="recognition_proposal", entity_id=proposal.id,
                 actor_id=actor, actor_role=role, old=dict(state=old), new=dict(state=proposal.state, kind=proposal.kind, key=proposal.key),
                 reason=reason, algorithm_version=ENGINE_VERSION)
    return proposal


def _active(db, kind, key):
    return db.execute(select(Overlay).where(Overlay.kind == kind, Overlay.key == key, Overlay.active.is_(True))).scalars().all()


def prepare(db, proposal_ids, *, title, actor, role=""):
    props = db.execute(select(Proposal).where(Proposal.id.in_(proposal_ids))).scalars().all()
    diff = dict(add=[], change=[], reject=[], conflicts=[], dependencies={})
    for p in props:
        if p.state != "approved":
            diff["reject"].append(dict(proposal=p.id, reason=f"proposal is {p.state}, only approved proposals are applied"))
            continue
        kind = OVERLAY_KIND.get(p.kind)
        current = _active(db, kind, p.key)
        if current and current[0].value != p.payload:
            diff["change"].append(dict(proposal=p.id, key=p.key, old=current[0].value, new=p.payload))
        elif current:
            diff["reject"].append(dict(proposal=p.id, reason="already active with the same value"))
        else:
            diff["add"].append(dict(proposal=p.id, kind=kind, key=p.key, value=p.payload))
        if p.kind == "oem_link":
            other = [o for o in db.execute(select(Overlay).where(Overlay.kind == "oem_link", Overlay.active.is_(True))).scalars()
                     if o.value.get("oem_key") == p.payload.get("oem_key") and o.value.get("type_name") != p.payload.get("type_name")]
            if other:
                diff["conflicts"].append(dict(proposal=p.id, reason="the OEM is already linked to another function", with_=other[0].key))
        if p.kind in ("oem_link", "new_type"):
            n = db.execute(select(RecognitionResult.id).where(RecognitionResult.oem_key == p.payload.get("oem_key", "-"))).all() if p.kind == "oem_link" else []
            diff["dependencies"][p.id] = dict(results_with_this_oem=len(n))
    b = Batch(id=str(uuid.uuid4()), state="prepared", title=title[:200], diff=diff, created_by=actor, created_at=now(), engine_version=ENGINE_VERSION)
    db.add(b)
    for p in props:
        if p.state == "approved":
            p.batch_id = b.id
    audit.record(db, category="admin_action", operation="batch.prepare", entity_type="recognition_batch", entity_id=b.id, actor_id=actor,
                 actor_role=role, new=dict(add=len(diff["add"]), change=len(diff["change"]), reject=len(diff["reject"]),
                 conflicts=len(diff["conflicts"])), batch_id=b.id, algorithm_version=ENGINE_VERSION)
    return b


def transition(db, batch, action, *, actor, role="", reason=""):
    allowed = dict(approve=("prepared",), reject=("prepared", "approved"), apply=("approved",), rollback=("applied",))[action]
    if batch.state not in allowed:
        raise ValueError(f"cannot {action} a {batch.state} batch")
    if action == "apply" and batch.diff.get("conflicts"):
        raise ValueError("the batch has unresolved conflicts; prepare a new batch without them")
    old = batch.state
    result = {}
    if action == "approve":
        batch.state, batch.approved_by, batch.approved_at = "approved", actor, now()
    elif action == "reject":
        batch.state = "rejected"
    elif action == "apply":
        result = _apply(db, batch)
        batch.state, batch.applied_at = "applied", now()
    elif action == "rollback":
        result = _rollback(db, batch, actor)
        batch.state, batch.rolled_back_at = "rolled_back", now()
    audit.record(db, category="data_change" if action in ("apply", "rollback") else "admin_action", operation="batch." + action,
                 entity_type="recognition_batch", entity_id=batch.id, actor_id=actor, actor_role=role, old=dict(state=old),
                 new=dict(state=batch.state, **result), reason=reason, batch_id=batch.id, algorithm_version=batch.engine_version)
    return batch, result


def _apply(db, batch):
    """Write the batch into the overlay. The rows it supersedes are remembered in the batch so that a rollback can
    put exactly those values back (they stay in the table, inactive, for history)."""
    n, applied = 0, []
    for item in batch.diff.get("add", []) + batch.diff.get("change", []):
        p = db.get(Proposal, item["proposal"])
        kind = OVERLAY_KIND[p.kind]
        superseded = []
        for old in _active(db, kind, p.key):
            old.active, old.reverted_at = False, now()   # superseded, kept for history
            superseded.append(old.id)
        row = Overlay(batch_id=batch.id, kind=kind, key=p.key, value=p.payload, active=True, created_at=now())
        db.add(row)
        db.flush()
        applied.append(dict(overlay_id=row.id, kind=kind, key=p.key, superseded=superseded))
        p.state = "applied"
        n += 1
    batch.diff = dict(batch.diff, applied=applied)       # reassigned, so the JSON column is written
    return dict(overlay_rows=n, superseded=sum(len(a["superseded"]) for a in applied))


def _rollback(db, batch, actor):
    """Deactivate the rows of this batch and re-activate the values they superseded, unless a later batch has changed
    the same entry since (then nothing is changed for that entry and a rollback_conflict proposal is created)."""
    reverted, restored, conflicts = 0, 0, 0
    superseded = {a["overlay_id"]: a.get("superseded", []) for a in (batch.diff or {}).get("applied", [])}
    for row in db.execute(select(Overlay).where(Overlay.batch_id == batch.id)).scalars().all():
        later = db.execute(select(Overlay).where(Overlay.kind == row.kind, Overlay.key == row.key, Overlay.batch_id != batch.id,
                                                 Overlay.created_at > row.created_at)).scalars().first()
        if later:
            conflicts += 1
            _upsert_proposal(db, "rollback_conflict", f"{batch.id}:{row.kind}:{row.key}",
                             dict(batch=batch.id, kind=row.kind, key=row.key, later_batch=later.batch_id),
                             dict(reason="a later batch changed the same entry"), 0, actor)
            continue
        if row.active:
            row.active, row.reverted_at = False, now()
            reverted += 1
        for old_id in superseded.get(row.id, []):
            old = db.get(Overlay, old_id)
            if old is not None and not old.active:
                old.active, old.reverted_at = True, None
                restored += 1
    for p in db.execute(select(Proposal).where(Proposal.batch_id == batch.id, Proposal.state == "applied")).scalars():
        p.state = "rolled_back"
    return dict(reverted=reverted, restored=restored, rollback_conflicts=conflicts)
