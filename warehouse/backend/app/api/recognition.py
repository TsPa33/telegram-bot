"""Part Recognition Engine 2.0 — platform API for CarPot CRM («Управління даними → Part Recognition Engine»).

Every route is platform level: the global engine never answers a workspace role. Permissions: app.recognition.access.
Reads never change data; writes are audited (recognition_audit_events) and never touch stock, prices or billing.
"""
from __future__ import annotations

import csv
import io
import uuid

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.api.catalogue import DB, Auth
from app.api.secure_route import SecureRoute
from app.models.recognition import (JOB_MODES, RecognitionAuditEvent as Event, RecognitionChangeBatch as Batch, RecognitionDecision,
                                    RecognitionJob as Job, RecognitionProposal as Proposal, RecognitionResult as Result,
                                    RecognitionRuleVersion as RuleVersion)
from app.recognition import access, analytics, audit, changes, equivalents, jobs
from app.recognition.engine import ENGINE_VERSION, STATUSES

router = APIRouter(route_class=SecureRoute, tags=["Part Recognition Engine"])
P = "/api/v1/platform/recognition"
READ_ONLY_MODES = ("analyse", "sample", "compare_versions")


def _current_vk(db):
    """Version key of the newest job (it covers the sources the job ran with); the base engine's key when no job ran yet."""
    vk = db.execute(select(Job.version_key).where(Job.state.in_(("completed", "running", "paused"))).order_by(Job.created_at.desc())
                    .limit(1)).scalar_one_or_none()
    return vk or jobs.engine().version_key


def _uid(who):
    return str(getattr(who.user, "id", ""))


def _job(j: Job):
    return dict(id=j.id, mode=j.mode, state=j.state, stage=j.stage, source=j.source, filters=j.filters, params=j.params,
                created_by=j.created_by, actor_type=j.actor_type, created_at=j.created_at, started_at=j.started_at, finished_at=j.finished_at,
                total=j.total, processed=j.processed, succeeded=j.succeeded, conflicts=j.conflicts, errors=j.errors, attempts=j.attempts,
                progress=round(j.processed / j.total, 4) if j.total else None, rows_per_second=(j.report or {}).get("rows_per_second"),
                eta_seconds=(j.report or {}).get("eta_seconds"), engine_version=j.engine_version, version_key=j.version_key,
                correlation_id=j.correlation_id, report=j.report, error=j.error, checkpoint=j.checkpoint)


def _result(r: Result, full=False):
    out = dict(id=r.id, source=r.source, catalogue=r.catalogue, source_id=r.source_id, manufacturer=r.manufacturer, model=r.model,
               title=r.title, oem_raw=r.oem_raw, oem_key=r.oem_key, type_status=r.type_status, type_id=r.type_id, type_name=r.type_name,
               oem_status=r.oem_status, attribute_status=r.attribute_status, compatibility_status=r.compatibility_status,
               master_status=r.master_status, side=r.side, position=r.position, version_key=r.version_key, engine_version=r.engine_version,
               job_id=r.job_id, created_at=r.created_at)
    if full:
        out["result"] = r.result
    return out


@router.get(P + "/access")
def my_access(who: Auth):
    perms, role = access.permissions_of(_uid(who))
    return dict(permissions=sorted(perms), role=role or None, platform_level=True)


@router.get(P + "/overview")
def overview(db: DB, who: Auth, version_key: str | None = None):
    access.require(who, "analytics.view")
    vk = version_key or _current_vk(db)
    counts = dict(db.execute(select(Result.type_status, func.count()).where(Result.version_key == vk).group_by(Result.type_status)).all())
    total = sum(counts.values())
    job_states = dict(db.execute(select(Job.state, func.count()).group_by(Job.state)).all())
    pending = db.execute(select(func.count()).select_from(Proposal).where(Proposal.state == "proposed")).scalar_one()
    return dict(engine_version=ENGINE_VERSION, version_key=vk, versions=jobs.engine().versions, results=total, type_status=counts,
                automatic_share=dict(numerator=counts.get("VERIFIED", 0) + counts.get("HIGH_CONFIDENCE", 0), denominator=total,
                                     definition="VERIFIED + HIGH_CONFIDENCE decisions / stored results of this version (not accuracy)"),
                jobs=job_states, proposals_pending=pending)


@router.get(P + "/sources")
def sources(db: DB, who: Auth):
    access.require(who, "analytics.view")
    from app.models.market_evidence import MarketEvidenceBatch as MB, MarketEvidenceOffer as MO
    offers = db.execute(select(func.count()).select_from(MO)).scalar_one()
    cats = db.execute(select(MO.manufacturer, MO.catalogue, func.count()).group_by(MO.manufacturer, MO.catalogue)).all()
    applied = db.execute(select(func.count()).select_from(MB).where(MB.state == "applied")).scalar_one()
    return dict(sources=[dict(id="market_evidence", label="Ринкові пропозиції (Aleto через Data Studio)", offers=offers, catalogues=len(cats),
                              batches_applied=applied, by_catalogue=[dict(manufacturer=m, catalogue=c, offers=n) for m, c, n in cats]),
                         dict(id="oracle", label="Oracle / TecDoc (read-only)", status="evidence through stored exports; live read-only access is a separate service"),
                         dict(id="partsbond", label="PartsBond (лише вже збережені відповіді)", status="no new paid requests"),
                         dict(id="images", label="CarPot Image Engine", status="NOT_CONNECTED")])


class JobIn(BaseModel):
    mode: str
    filters: dict = Field(default_factory=dict)
    params: dict = Field(default_factory=dict)
    idempotency_key: str | None = None


@router.get(P + "/jobs")
def list_jobs(db: DB, who: Auth, state: str | None = None, limit: int = Query(50, le=200)):
    access.require(who, "analytics.view")
    q = select(Job).order_by(Job.created_at.desc()).limit(limit)
    if state:
        q = q.where(Job.state == state)
    return dict(items=[_job(j) for j in db.execute(q).scalars()], modes=JOB_MODES)


@router.post(P + "/jobs", status_code=201)
def create_job(body: JobIn, db: DB, who: Auth):
    role = access.require(who, "dryrun.run" if body.mode in READ_ONLY_MODES else "jobs.run")
    if body.mode not in JOB_MODES:
        raise HTTPException(422, "Невідомий режим обробки")
    if body.mode == "prepare_batch":
        raise HTTPException(422, "Пакет змін готується з пропозицій: POST /batches")
    allowed = {"manufacturer", "model_key", "catalogue", "oem", "article", "year", "observed_from", "type_status", "version_key"}
    if set(body.filters) - allowed:
        raise HTTPException(422, "Непідтримуваний фільтр: " + ", ".join(sorted(set(body.filters) - allowed)))
    job, created = jobs.create(db, mode=body.mode, filters=body.filters, params=body.params, actor_id=_uid(who), actor_role=role,
                               idempotency_key=body.idempotency_key)
    db.commit()
    return dict(_job(job), created=created)


@router.get(P + "/jobs/{job_id}")
def get_job(job_id: str, db: DB, who: Auth):
    access.require(who, "analytics.view")
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Завдання не знайдено")
    return _job(job)


@router.post(P + "/jobs/{job_id}/{action}")
def control_job(job_id: str, action: str, db: DB, who: Auth):
    if action not in ("pause", "resume", "cancel", "retry", "step"):
        raise HTTPException(404, "Невідома дія")
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Завдання не знайдено")
    role = access.require(who, "dryrun.run" if job.mode in READ_ONLY_MODES else "jobs.run")
    try:
        if action == "step":
            n = jobs.step(db, job, batch_size=jobs.BATCH_SIZE)
            db.commit()
            return dict(_job(job), step_rows=n)
        jobs.control(db, job, action, actor_id=_uid(who), actor_role=role)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return _job(job)


class OfferIn(BaseModel):
    title: str = Field(min_length=1, max_length=400)
    oem: str = ""
    manufacturer: str = ""
    model: str = ""
    category: str = ""
    subcategory: str = ""


@router.post(P + "/recognise")
def recognise(body: OfferIn, db: DB, who: Auth):
    """Dry-run of one offer with the full explanation. Nothing is stored."""
    access.require(who, "dryrun.run")
    offer = dict(source="manual", article="dry-run", title=body.title, oem=body.oem, manufacturer=body.manufacturer, model=body.model,
                 paths=[[body.category, body.subcategory]] if body.category or body.subcategory else [])
    return jobs.engine_for(db).recognise_offer(offer)


@router.get(P + "/results")
def list_results(db: DB, who: Auth, version_key: str | None = None, type_status: str | None = None, oem_status: str | None = None,
                 manufacturer: str | None = None, model: str | None = None, catalogue: str | None = None, type_name: str | None = None,
                 q: str | None = None, oem: str | None = None, offset: int = 0, limit: int = Query(50, le=500)):
    access.require(who, "evidence.view")
    vk = version_key or _current_vk(db)
    s = select(Result).where(Result.version_key == vk)
    for col, val in ((Result.type_status, type_status), (Result.oem_status, oem_status), (Result.manufacturer, manufacturer),
                     (Result.model, model), (Result.catalogue, catalogue), (Result.type_name, type_name)):
        if val:
            s = s.where(col == val)
    if oem:
        s = s.where(or_(Result.oem_key.contains(oem.upper().replace(" ", "")), Result.oem_raw.contains(oem)))
    if q:
        s = s.where(Result.title.ilike(f"%{q}%"))
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    rows = db.execute(s.order_by(Result.id).offset(offset).limit(limit)).scalars().all()
    return dict(total=total, items=[_result(r) for r in rows], version_key=vk)


@router.get(P + "/results/{result_id}")
def get_result(result_id: int, db: DB, who: Auth):
    access.require(who, "evidence.view")
    r = db.get(Result, result_id)
    if not r:
        raise HTTPException(404, "Результат не знайдено")
    return _result(r, full=True)


@router.get(P + "/conflicts")
def conflicts(db: DB, who: Auth, version_key: str | None = None, offset: int = 0, limit: int = Query(50, le=500)):
    access.require(who, "evidence.view")
    vk = version_key or _current_vk(db)
    s = select(Result).where(Result.version_key == vk, or_(Result.type_status.in_(("CONFLICT", "AMBIGUOUS")), Result.oem_status == "CONFLICT",
                                                            Result.attribute_status == "CONFLICT"))
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    return dict(total=total, items=[_result(r) for r in db.execute(s.order_by(Result.id).offset(offset).limit(limit)).scalars()])


@router.get(P + "/dictionaries")
def dictionaries(who: Auth):
    access.require(who, "analytics.view")
    eng = jobs.engine()
    lex = eng.lexicon
    return dict(lexicon=dict(version=lex.version, sha256=lex.sha256, rules=[dict(id=r.id, target=r.target, kind=r.kind, specificity=r.specificity,
                groups=[list(g) for g in r.groups], first=list(r.first), none=list(r.none)) for r in lex.rules]),
                equivalents=dict(sha256=equivalents.load()[2], groups=equivalents.load()[1]), statuses=STATUSES)


@router.get(P + "/rules")
def rules(db: DB, who: Auth):
    access.require(who, "analytics.view")
    rows = db.execute(select(RuleVersion).order_by(RuleVersion.created_at.desc())).scalars().all()
    return dict(active=jobs.engine().versions, registered=[dict(id=r.id, kind=r.kind, name=r.name, version=r.version, sha256=r.sha256,
                author=r.author, rationale=r.rationale, tests=r.tests, enabled=r.enabled, created_at=r.created_at) for r in rows])


class RuleIn(BaseModel):
    kind: str = Field(pattern="^(lexicon|equivalents|guards|engine|rule)$")
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=80)
    sha256: str = Field(min_length=64, max_length=64)
    rationale: str = Field(min_length=10)
    tests: list = Field(min_length=1)


@router.post(P + "/rules", status_code=201)
def register_rule(body: RuleIn, db: DB, who: Auth):
    role = access.require(who, "rules.manage" if body.kind != "equivalents" else "dictionaries.manage")
    from datetime import datetime, timezone
    r = RuleVersion(id=str(uuid.uuid4()), kind=body.kind, name=body.name, version=body.version, sha256=body.sha256, author=_uid(who),
                    rationale=body.rationale, tests=body.tests, enabled=True, created_at=datetime.now(timezone.utc))
    db.add(r)
    audit.record(db, category="admin_action", operation="rule.register", entity_type="recognition_rule", entity_id=r.id, actor_id=_uid(who),
                 actor_role=role, new=body.model_dump(), algorithm_version=ENGINE_VERSION)
    db.commit()
    return dict(id=r.id)


@router.post(P + "/rules/{rule_id}/{action}")
def toggle_rule(rule_id: str, action: str, db: DB, who: Auth):
    role = access.require(who, "rules.manage")
    if action not in ("enable", "disable"):
        raise HTTPException(404, "Невідома дія")
    r = db.get(RuleVersion, rule_id)
    if not r:
        raise HTTPException(404, "Правило не знайдено")
    old = r.enabled
    r.enabled = action == "enable"
    audit.record(db, category="admin_action", operation="rule." + action, entity_type="recognition_rule", entity_id=r.id, actor_id=_uid(who),
                 actor_role=role, old=dict(enabled=old), new=dict(enabled=r.enabled), algorithm_version=ENGINE_VERSION,
                 reason="dependent results are re-processed by a reprocess job of the affected filter")
    db.commit()
    return dict(id=r.id, enabled=r.enabled)


@router.get(P + "/proposals")
def list_proposals(db: DB, who: Auth, kind: str | None = None, state: str | None = "proposed", offset: int = 0, limit: int = Query(50, le=500)):
    access.require(who, "evidence.view")
    s = select(Proposal)
    if kind:
        s = s.where(Proposal.kind == kind)
    if state:
        s = s.where(Proposal.state == state)
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    rows = db.execute(s.order_by(Proposal.support.desc(), Proposal.created_at).offset(offset).limit(limit)).scalars()
    return dict(total=total, items=[dict(id=p.id, kind=p.kind, key=p.key, payload=p.payload, evidence=p.evidence, support=p.support,
                                         state=p.state, batch_id=p.batch_id, created_at=p.created_at, decided_by=p.decided_by) for p in rows])


@router.post(P + "/proposals/generate")
def generate_proposals(db: DB, who: Auth, version_key: str | None = None):
    access.require(who, "jobs.run")
    out = changes.generate(db, version_key or _current_vk(db), actor=_uid(who))
    db.commit()
    return dict(created=out)


class DecisionIn(BaseModel):
    reason: str = ""


@router.post(P + "/proposals/{proposal_id}/{verdict}")
def decide_proposal(proposal_id: str, verdict: str, body: DecisionIn, db: DB, who: Auth):
    role = access.require(who, "proposals.approve")
    if verdict not in ("approve", "reject"):
        raise HTTPException(404, "Невідома дія")
    p = db.get(Proposal, proposal_id)
    if not p:
        raise HTTPException(404, "Пропозицію не знайдено")
    try:
        changes.decide(db, p, verdict, actor=_uid(who), role=role, reason=body.reason)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return dict(id=p.id, state=p.state)


class BatchIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    proposal_ids: list[str] = Field(min_length=1, max_length=5000)


def _batch(b: Batch):
    return dict(id=b.id, state=b.state, title=b.title, diff=b.diff, created_by=b.created_by, created_at=b.created_at, approved_by=b.approved_by,
                approved_at=b.approved_at, applied_at=b.applied_at, rolled_back_at=b.rolled_back_at, engine_version=b.engine_version)


@router.get(P + "/batches")
def list_batches(db: DB, who: Auth):
    access.require(who, "evidence.view")
    return dict(items=[_batch(b) for b in db.execute(select(Batch).order_by(Batch.created_at.desc()).limit(100)).scalars()])


@router.post(P + "/batches", status_code=201)
def prepare_batch(body: BatchIn, db: DB, who: Auth):
    role = access.require(who, "proposals.approve")
    b = changes.prepare(db, body.proposal_ids, title=body.title, actor=_uid(who), role=role)
    db.commit()
    return _batch(b)


@router.post(P + "/batches/{batch_id}/{action}")
def batch_action(batch_id: str, action: str, body: DecisionIn, db: DB, who: Auth):
    perm = {"approve": "proposals.approve", "reject": "proposals.approve", "apply": "changes.apply", "rollback": "changes.rollback"}.get(action)
    if not perm:
        raise HTTPException(404, "Невідома дія")
    role = access.require(who, perm)
    b = db.get(Batch, batch_id)
    if not b:
        raise HTTPException(404, "Пакет не знайдено")
    try:
        _, result = changes.transition(db, b, action, actor=_uid(who), role=role, reason=body.reason)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return dict(_batch(b), result=result)


class FeedbackIn(BaseModel):
    key: str = Field(min_length=3, max_length=200)
    type_name: str | None = None
    verdict: str = Field(pattern="^(confirmed|rejected)$")
    evidence: dict = Field(default_factory=dict)


@router.post(P + "/decisions", status_code=201)
def feedback(body: FeedbackIn, db: DB, who: Auth):
    """Human-confirmed knowledge (Feedback Engine). Automatic results never become decisions by themselves."""
    role = access.require(who, "proposals.approve")
    from datetime import datetime, timezone
    eng = jobs.engine()
    if body.type_name and body.type_name not in eng.by_name:
        raise HTTPException(422, "Такого канонічного типу немає")
    d = RecognitionDecision(id=str(uuid.uuid4()), key=body.key, type_id=eng.by_name.get(body.type_name or ""), type_name=body.type_name,
                            verdict=body.verdict, basis="human", actor=_uid(who), evidence=body.evidence, created_at=datetime.now(timezone.utc))
    db.add(d)
    audit.record(db, category="decision", operation="decision." + body.verdict, entity_type="recognition_decision", entity_id=d.id,
                 actor_id=_uid(who), actor_role=role, new=body.model_dump(), evidence_source="human", algorithm_version=ENGINE_VERSION)
    db.commit()
    return dict(id=d.id)


@router.get(P + "/decisions")
def list_decisions(db: DB, who: Auth, limit: int = Query(100, le=500)):
    access.require(who, "evidence.view")
    rows = db.execute(select(RecognitionDecision).order_by(RecognitionDecision.created_at.desc()).limit(limit)).scalars()
    return dict(items=[dict(id=d.id, key=d.key, type_name=d.type_name, verdict=d.verdict, basis=d.basis, actor=d.actor, revoked=d.revoked,
                            created_at=d.created_at) for d in rows])


@router.get(P + "/quality")
def quality(db: DB, who: Auth, version_key: str | None = None):
    access.require(who, "analytics.view")
    vk = version_key or _current_vk(db)
    rows = db.execute(select(Result.type_status, Result.type_name, Result.oem_key, Result.oem_status, Result.attribute_status,
                             Result.compatibility_status, Result.master_status, Result.manufacturer, Result.model, Result.catalogue,
                             Result.source_id).where(Result.version_key == vk)).all()
    light = [dict(type_status=r[0], type_name=r[1], oem_key=r[2], oem_status=r[3], attribute_status=r[4], compatibility_status=r[5],
                  master_status=r[6], manufacturer=r[7], model=r[8], catalogue=r[9], article=r[10]) for r in rows]
    return analytics.summarise(light, sample=f"stored results of version {vk}", version_key=vk)


@router.get(P + "/coverage")
def coverage(db: DB, who: Auth, version_key: str | None = None):
    access.require(who, "analytics.view")
    return dict(coverage=quality(db, who, version_key)["coverage"])


@router.get(P + "/versions")
def versions(db: DB, who: Auth):
    access.require(who, "analytics.view")
    rows = db.execute(select(Result.version_key, Result.engine_version, func.count()).group_by(Result.version_key, Result.engine_version)).all()
    return dict(active=dict(jobs.engine().versions, version_key=jobs.engine().version_key),
                stored=[dict(version_key=v, engine_version=e, results=n) for v, e, n in rows])


@router.get(P + "/audit")
def audit_log(db: DB, who: Auth, category: str | None = None, entity_type: str | None = None, entity_id: str | None = None,
              job_id: str | None = None, batch_id: str | None = None, actor_id: str | None = None, offset: int = 0, limit: int = Query(100, le=500)):
    access.require(who, "audit.view")
    s = select(Event)
    for col, val in ((Event.category, category), (Event.entity_type, entity_type), (Event.entity_id, entity_id), (Event.job_id, job_id),
                     (Event.batch_id, batch_id), (Event.actor_id, actor_id)):
        if val:
            s = s.where(col == val)
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    rows = db.execute(s.order_by(Event.id.desc()).offset(offset).limit(limit)).scalars()
    return dict(total=total, retention=audit.RETENTION, items=[dict(event_id=e.event_id, occurred_at=e.occurred_at, category=e.category,
                actor_id=e.actor_id, actor_type=e.actor_type, actor_role=e.actor_role, operation=e.operation, entity_type=e.entity_type,
                entity_id=e.entity_id, old_value=e.old_value, new_value=e.new_value, reason=e.reason, evidence_source=e.evidence_source,
                job_id=e.job_id, batch_id=e.batch_id, correlation_id=e.correlation_id, algorithm_version=e.algorithm_version,
                status=e.status, result=e.result, error=e.error) for e in rows])


@router.get(P + "/export/results.csv")
def export_results(db: DB, who: Auth, version_key: str | None = None, type_status: str | None = None):
    access.require(who, "reports.export")
    vk = version_key or _current_vk(db)
    s = select(Result).where(Result.version_key == vk).order_by(Result.id)
    if type_status:
        s = s.where(Result.type_status == type_status)
    audit.record(db, category="admin_action", operation="export.results", entity_type="recognition_results", entity_id=vk, actor_id=_uid(who),
                 new=dict(type_status=type_status), algorithm_version=ENGINE_VERSION)
    db.commit()
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf)
    w.writerow(["source", "catalogue", "source_id", "manufacturer", "model", "title", "oem_raw", "oem_key", "type_status", "type_name",
                "oem_status", "attribute_status", "compatibility_status", "master_status", "side", "position", "engine_version"])
    for r in db.execute(s.limit(200000)).scalars():
        w.writerow([r.source, r.catalogue, r.source_id, r.manufacturer, r.model, r.title, r.oem_raw, r.oem_key, r.type_status, r.type_name or "",
                    r.oem_status, r.attribute_status, r.compatibility_status, r.master_status, r.side, r.position, r.engine_version])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="recognition-{vk}.csv"'})


# ------------------------------------------------------------------------------------------------ OEM First: OEM Registry
from app.models.recognition import (RecognitionOemLookup as OemLookup, RecognitionOemRegistry as OemRow,  # noqa: E402
                                    RecognitionOemRegistryHistory as OemHistory, RecognitionOemSource as OemSource)
from app.recognition import oem as oemlib, oem_store  # noqa: E402


def _oem_row(r: OemRow, full=False):
    out = dict(key=r.key, scope=r.scope, code=r.code, raw=r.raw, catalog_name=r.catalog_name, uk_name=r.uk_name, type_id=r.type_id,
               type_name=r.type_name, category=r.category, subcategory=r.subcategory, status=r.status, reason=r.reason,
               lookup_state=r.lookup_state, lookup_attempts=r.lookup_attempts, last_lookup_at=r.last_lookup_at, offers=r.offers,
               revision=r.revision, updated_at=r.updated_at, sources=sorted({e.get("source") for e in (r.evidence or [])}),
               fitment_verified=False)
    if full:
        out.update(attributes=r.attributes, replacements=r.replacements, applications=r.applications, images=r.images, evidence=r.evidence)
    return out


@router.get(P + "/oem-registry")
def oem_search(db: DB, who: Auth, q: str | None = None, status: str | None = None, scope: str | None = None,
               offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    """Search by number (any spelling: formatting is removed), catalogue name or type."""
    access.require(who, "evidence.view")
    s = select(OemRow)
    if q:
        code = oemlib.code_of(q)
        s = s.where(or_(OemRow.code == code, OemRow.code.like(code + "%"), OemRow.catalog_name.ilike(f"%{q}%"), OemRow.type_name.ilike(f"%{q}%")))
    if status:
        s = s.where(OemRow.status == status)
    if scope:
        s = s.where(OemRow.scope == scope.upper())
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    rows = db.execute(s.order_by(OemRow.offers.desc(), OemRow.key).offset(offset).limit(limit)).scalars()
    return dict(total=total, items=[_oem_row(r) for r in rows])


@router.get(P + "/oem-registry/{key}")
def oem_entry(key: str, db: DB, who: Auth):
    """One number: catalogue facts, every evidence with its source, history of changes, lookups made, results that use it."""
    access.require(who, "evidence.view")
    r = db.execute(select(OemRow).where(OemRow.key == key)).scalar_one_or_none()
    if not r:
        raise HTTPException(404, "OEM не знайдено в реєстрі")
    hist = db.execute(select(OemHistory).where(OemHistory.key == key).order_by(OemHistory.revision.desc()).limit(100)).scalars()
    looks = db.execute(select(OemLookup).where(OemLookup.key == key).order_by(OemLookup.id.desc()).limit(100)).scalars()
    used = db.execute(select(func.count(Result.id)).where(Result.oem_key == key)).scalar_one()
    return dict(_oem_row(r, full=True), results_using=used,
                history=[dict(revision=h.revision, old=h.old_value, new=h.new_value, actor=h.actor, reason=h.reason, at=h.created_at) for h in hist],
                lookups=[dict(source=x.source_id, outcome=x.outcome, cost=x.cost, duration_ms=x.duration_ms, at=x.created_at) for x in looks],
                note="A registry type is a fact about the number; it is not a verified fitment for a VIN or a modification.")


class OemDecisionIn(BaseModel):
    verdict: str = Field(pattern="^(confirmed|rejected)$")
    type_name: str | None = None
    reason: str = Field(min_length=3, max_length=2000)


@router.post(P + "/oem-registry/{key}/decision", status_code=201)
def oem_decide(key: str, body: OemDecisionIn, db: DB, who: Auth):
    """Confirm or reject the function of a number. The next run of the engine uses it (no code or rule change needed)."""
    role = access.require(who, "proposals.approve")
    if body.verdict == "confirmed" and (not body.type_name or body.type_name not in jobs.engine().by_name):
        raise HTTPException(422, "Такого канонічного типу немає")
    try:
        d, row = oem_store.human_decision(db, key, body.verdict, body.type_name, actor=_uid(who), role=role, reason=body.reason)
    except ValueError as e:
        raise HTTPException(422, str(e))
    db.commit()
    return dict(decision=d.id, entry=_oem_row(row))


@router.get(P + "/oem-queue")
def oem_queue(db: DB, who: Auth, limit: int = Query(100, ge=1, le=500)):
    """Numbers without a catalogue fact, most demanded first (listings carrying them)."""
    access.require(who, "evidence.view")
    s = select(OemRow).where(OemRow.status.in_(("UNRESOLVED", "CANDIDATE", "CONFLICT")))
    total = db.execute(select(func.count()).select_from(s.subquery())).scalar_one()
    rows = db.execute(s.order_by(OemRow.offers.desc(), OemRow.key).limit(limit)).scalars()
    return dict(total=total, items=[_oem_row(r) for r in rows])


@router.post(P + "/oem-registry/{key}/requeue")
def oem_requeue(key: str, db: DB, who: Auth):
    """Ask the enabled sources about this number again (explicit; a number is never re-fetched implicitly)."""
    role = access.require(who, "jobs.run")
    r = db.execute(select(OemRow).where(OemRow.key == key)).scalar_one_or_none()
    if not r:
        raise HTTPException(404, "OEM не знайдено в реєстрі")
    old = r.lookup_state
    r.lookup_state = "queued"
    audit.record(db, category="admin_action", operation="oem_registry.requeue", entity_type="oem_registry", entity_id=key, actor_id=_uid(who),
                 actor_role=role, old=dict(lookup_state=old), new=dict(lookup_state="queued"), algorithm_version=ENGINE_VERSION)
    db.commit()
    return _oem_row(r)


@router.get(P + "/oem-sources")
def oem_sources(db: DB, who: Auth):
    access.require(who, "analytics.view")
    oem_store.ensure_sources(db)
    db.commit()
    used = {s: (n, c) for s, n, c in db.execute(select(OemLookup.source_id, func.count(OemLookup.id), func.coalesce(func.sum(OemLookup.cost), 0))
                                                .group_by(OemLookup.source_id)).all()}
    return dict(items=[dict(id=s.id, name=s.name, access=s.access, paid=s.paid, cost_per_request=s.cost_per_request,
                            automated_allowed=s.automated_allowed, reuse_allowed=s.reuse_allowed, enabled=s.enabled,
                            rate_per_minute=s.rate_per_minute, terms=s.terms, version=s.version, lookups=used.get(s.id, (0, 0))[0],
                            cost=float(used.get(s.id, (0, 0))[1])) for s in db.execute(select(OemSource).order_by(OemSource.id)).scalars()])


@router.post(P + "/oem-sources/{source_id}/{action}")
def oem_source_toggle(source_id: str, action: str, db: DB, who: Auth):
    """Enable / disable a source. A source whose terms forbid automated access or that is paid cannot be enabled here."""
    role = access.require(who, "sources.manage")
    if action not in ("enable", "disable"):
        raise HTTPException(404, "Невідома дія")
    oem_store.ensure_sources(db)
    s = db.get(OemSource, source_id)
    if not s:
        raise HTTPException(404, "Джерело не знайдено")
    if action == "enable" and (not s.automated_allowed or s.paid):
        raise HTTPException(409, "Умови джерела не дозволяють автоматизований доступ або воно платне: лише ручна довідка")
    old = s.enabled
    from datetime import datetime, timezone
    s.enabled, s.updated_at = action == "enable", datetime.now(timezone.utc)
    audit.record(db, category="admin_action", operation="oem_source." + action, entity_type="oem_source", entity_id=s.id, actor_id=_uid(who),
                 actor_role=role, old=dict(enabled=old), new=dict(enabled=s.enabled), algorithm_version=ENGINE_VERSION)
    db.commit()
    return dict(id=s.id, enabled=s.enabled)


@router.get(P + "/oem-coverage")
def oem_coverage(db: DB, who: Auth):
    """Registry coverage: numbers and listings by status and make (numerator / denominator stated)."""
    access.require(who, "analytics.view")
    rows = db.execute(select(OemRow.scope, OemRow.status, func.count(OemRow.id), func.coalesce(func.sum(OemRow.offers), 0))
                      .group_by(OemRow.scope, OemRow.status)).all()
    numbers = sum(r[2] for r in rows)
    listings = sum(int(r[3]) for r in rows)
    typed = [r for r in rows if r[1] in ("CONFIRMED", "CATALOGUE")]
    return dict(numbers=numbers, listings=listings,
                typed_numbers=dict(numerator=sum(r[2] for r in typed), denominator=numbers),
                typed_listings=dict(numerator=sum(int(r[3]) for r in typed), denominator=listings),
                by_scope_status=[dict(scope=r[0], status=r[1], numbers=r[2], listings=int(r[3])) for r in rows],
                definition="typed = status CONFIRMED or CATALOGUE (a catalogue or a person names the function of the number)")


@router.get(P + "/oem-costs")
def oem_costs(db: DB, who: Auth):
    """Lookups per source and outcome with their cost. Paid sources are disabled; cost stays 0 unless a source is paid."""
    access.require(who, "analytics.view")
    rows = db.execute(select(OemLookup.source_id, OemLookup.outcome, func.count(OemLookup.id), func.coalesce(func.sum(OemLookup.cost), 0),
                             func.coalesce(func.avg(OemLookup.duration_ms), 0)).group_by(OemLookup.source_id, OemLookup.outcome)).all()
    return dict(items=[dict(source=r[0], outcome=r[1], lookups=r[2], cost=float(r[3]), avg_ms=round(float(r[4]), 1)) for r in rows],
                total_cost=float(sum(r[3] for r in rows)), paid_requests_made=sum(r[2] for r in rows if float(r[3]) > 0))
