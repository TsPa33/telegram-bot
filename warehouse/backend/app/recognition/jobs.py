"""Processing Job Manager: bounded, resumable, idempotent recognition jobs.

  * one job = one filter + one mode + one algorithm version; created once per idempotency key;
  * work happens in steps of `batch_size` rows read after the checkpoint (catalogue, article); every step commits its
    results and the new checkpoint in one transaction, so a restart resumes exactly after the last committed step;
  * results are upserted on (source, catalogue, source_id, version_key): re-running a step changes nothing;
  * pause / resume / cancel only change the state; a running step finishes its transaction, nothing is rolled back
    half-way and no catalogue, stock or price row is touched by any mode (results live in recognition_results);
  * one worker thread at most per process, one step at a time, sleep between steps (backpressure), retries with a cap.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.models.recognition import JOB_MODES, RecognitionJob, RecognitionResult
from app.recognition import adapters, audit
from app.recognition.engine import ENGINE_VERSION, RecognitionEngine, Sources

log = logging.getLogger(__name__)
BATCH_SIZE = int(os.getenv("WAREHOUSE_RECOGNITION_BATCH", "200"))
STEP_PAUSE = float(os.getenv("WAREHOUSE_RECOGNITION_STEP_PAUSE", "0.5"))
MAX_ATTEMPTS = 3
STALE = timedelta(minutes=10)
SAMPLE_LIMIT = 1000
_ENGINE = None
_LOCK = threading.Lock()
_COLLECTIVE = {}            # (base version key, population size) -> CollectiveIndex built from the database
_FULL = {}                  # sources fingerprint -> engine with full sources


def now():
    return datetime.now(timezone.utc)


def engine():
    """Base engine (vocabulary, rule versions). It has NO evidence sources: never use it to decide offers of a job."""
    global _ENGINE
    with _LOCK:
        if _ENGINE is None:
            _ENGINE = RecognitionEngine(Sources())
        return _ENGINE


def _collective_for(db):
    """Collective OEM index over the whole stored population (title-only first pass), built once per population size."""
    from app.recognition import collective as coll
    path = os.getenv("WAREHOUSE_RECOGNITION_COLLECTIVE_FILE")
    if path and os.path.exists(path):
        key = ("file", path, os.path.getmtime(path))
        if key not in _COLLECTIVE:
            _COLLECTIVE[key] = coll.CollectiveIndex.load(path)
        return _COLLECTIVE[key]
    size = adapters.market_evidence_count(db, {})
    key = (engine().version_key, size)
    if key not in _COLLECTIVE:
        offers, after = [], None
        while True:
            page = adapters.market_evidence_page(db, after=after, limit=2000, filters={})
            if not page:
                break
            offers.extend(page)
            after = (page[-1]["catalogue"], page[-1]["article"])
        _COLLECTIVE.clear()
        _COLLECTIVE[key] = coll.build(offers, engine())
    return _COLLECTIVE[key]


def _catalogue_for():
    folder = os.getenv("WAREHOUSE_RECOGNITION_CATALOGUE_DIR")
    epc = os.getenv("WAREHOUSE_RECOGNITION_PARTSBOND_EPC")
    if not folder and not epc:
        return None
    from app.recognition.catalogue_index import CatalogueIndex
    idx = CatalogueIndex()
    if folder and os.path.isdir(folder):
        idx.load_oracle_graphs(folder)
    if epc and os.path.exists(epc):
        idx.load_partsbond_epc(epc)
    return idx


def engine_for(db, *, collective=True):
    """The engine a job (or the CRM preview) must use: confirmed knowledge, OEM Registry, collective index and stored
    catalogue exports. Its version key covers the versions of all these sources, so results of another state are not reused."""
    from app.recognition import knowledge as kn
    k = kn.load_knowledge(db)
    reg = kn.load_registry(db, k)
    coll_idx = _collective_for(db) if collective else None
    fp = (k.fingerprint(), reg.fingerprint(), id(coll_idx), os.getenv("WAREHOUSE_RECOGNITION_CATALOGUE_DIR"),
          os.getenv("WAREHOUSE_RECOGNITION_PARTSBOND_EPC"))
    with _LOCK:
        if fp not in _FULL:
            _FULL.clear()
            _FULL[fp] = RecognitionEngine(Sources(collective=coll_idx, catalogue=_catalogue_for(), registry=reg, knowledge=k))
        return _FULL[fp]


def input_sha(offer):
    keys = ("source", "catalogue", "article", "manufacturer", "model", "title", "oem", "condition", "paths", "year_from", "year_to")
    return hashlib.sha256(json.dumps({k: offer.get(k) for k in keys}, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def create(db, *, mode, filters, params, actor_id, actor_type="USER", actor_role="", idempotency_key=None):
    if mode not in JOB_MODES:
        raise ValueError(f"unknown mode {mode}")
    eng = engine()
    key = idempotency_key or hashlib.sha256(json.dumps([mode, filters, params, eng.version_key, actor_id], sort_keys=True,
                                                         default=str).encode()).hexdigest()[:64]
    existing = db.execute(select(RecognitionJob).where(RecognitionJob.idempotency_key == key)).scalar_one_or_none()
    if existing:
        return existing, False
    job = RecognitionJob(id=str(uuid.uuid4()), idempotency_key=key, mode=mode, state="queued", source=params.get("source", "market_evidence"),
                         filters=filters or {}, params=params or {}, created_by=str(actor_id), actor_type=actor_type, created_at=now(),
                         stage="queued", checkpoint={}, engine_version=ENGINE_VERSION, version_key=eng.version_key,
                         correlation_id=str(uuid.uuid4()), report={}, processed=0, succeeded=0, conflicts=0, errors=0, attempts=0)
    db.add(job)
    audit.record(db, category="admin_action" if actor_type == "USER" else "system_operation", operation="job.create",
                 entity_type="recognition_job", entity_id=job.id, actor_id=actor_id, actor_type=actor_type, actor_role=actor_role,
                 new=dict(mode=mode, filters=filters, params=params), job_id=job.id, correlation_id=job.correlation_id,
                 algorithm_version=ENGINE_VERSION)
    return job, True


TRANSITIONS = {"pause": ({"queued", "running"}, "paused"), "resume": ({"paused"}, "queued"),
               "cancel": ({"queued", "running", "paused"}, "cancelled"), "retry": ({"failed", "cancelled"}, "queued")}


def control(db, job, action, *, actor_id, actor_role=""):
    allowed, target = TRANSITIONS[action]
    if job.state not in allowed:
        raise ValueError(f"cannot {action} a {job.state} job")
    old = job.state
    job.state = target
    job.stage = target if target != "queued" else "queued"
    if action == "retry":
        job.attempts = 0
        job.error = None
        job.finished_at = None
    if action == "cancel":
        job.finished_at = now()
    audit.record(db, category="admin_action", operation="job." + action, entity_type="recognition_job", entity_id=job.id, actor_id=actor_id,
                 actor_role=actor_role, old=dict(state=old), new=dict(state=job.state), job_id=job.id, correlation_id=job.correlation_id,
                 algorithm_version=job.engine_version)
    return job


def _previous_status_keep(db, job, rows):
    want = {"reprocess_unresolved": ("UNRESOLVED", "AMBIGUOUS", "CANDIDATE"), "reprocess_conflicts": ("CONFLICT",)}.get(job.mode)
    if not want:
        return rows
    prev = job.params.get("previous_version_key")
    if not prev:
        return rows
    keys = {(r["catalogue"], r["article"]) for r in rows}
    found = db.execute(select(RecognitionResult.catalogue, RecognitionResult.source_id, RecognitionResult.type_status).where(
        RecognitionResult.version_key == prev, RecognitionResult.source_id.in_([k[1] for k in keys]))).all()
    keep = {(c, s) for c, s, st in found if st in want}
    return [r for r in rows if (r["catalogue"], r["article"]) in keep]


def step(db, job, *, batch_size=BATCH_SIZE, source_rows=None):
    """Process one page after the checkpoint. Returns the number of rows read (0 = finished)."""
    if job.state not in ("queued", "running"):
        return 0
    if job.state == "queued":
        job.state, job.stage, job.started_at = "running", "processing", job.started_at or now()
        if job.total is None and job.source == "market_evidence":
            job.total = min(adapters.market_evidence_count(db, job.filters), SAMPLE_LIMIT) if job.mode == "sample" else adapters.market_evidence_count(db, job.filters)
    after = tuple(job.checkpoint["after"]) if job.checkpoint.get("after") else None
    limit = batch_size
    if job.mode == "sample":
        limit = max(0, min(batch_size, int(job.params.get("limit", SAMPLE_LIMIT)) - job.processed))
    rows = source_rows(after, limit) if source_rows else adapters.market_evidence_page(db, after=after, limit=limit, filters=job.filters)
    if not rows or limit == 0:
        _finish(db, job)
        return 0
    started = time.perf_counter()
    eng = engine_for(db)
    if job.version_key != eng.version_key:
        # the version key covers the sources; a job records the state it actually ran with
        job.version_key = eng.version_key
        job.report = dict(job.report, sources=eng.versions.get("sources", {}))
    todo = _previous_status_keep(db, job, rows)
    store = job.mode not in ("analyse", "compare_versions")
    counts = dict(succeeded=0, conflicts=0, errors=0)
    by_status = dict(job.report.get("type_status") or {})
    for offer in todo:
        try:
            r = eng.recognise_offer(offer)
        except Exception as exc:   # one bad row never stops the job; it is counted and logged
            counts["errors"] += 1
            log.warning("recognition row failed %s/%s: %s", offer.get("catalogue"), offer.get("article"), exc)
            continue
        st = r["type"]["status"]
        by_status[st] = by_status.get(st, 0) + 1
        if st in ("VERIFIED", "HIGH_CONFIDENCE"):
            counts["succeeded"] += 1
        elif st == "CONFLICT":
            counts["conflicts"] += 1
        if store:
            _upsert(db, job, offer, r)
    job.processed += len(rows)
    job.succeeded += counts["succeeded"]
    job.conflicts += counts["conflicts"]
    job.errors += counts["errors"]
    last = rows[-1]
    elapsed = time.perf_counter() - started
    rate = round(len(rows) / elapsed, 1) if elapsed > 0 else None
    eta = round((job.total - job.processed) / rate) if rate and job.total and job.total > job.processed else None
    job.checkpoint = dict(after=[last["catalogue"], last["article"]], steps=job.checkpoint.get("steps", 0) + 1)
    job.report = dict(job.report, type_status=by_status, rows_per_second=rate, eta_seconds=eta, last_step_at=now().isoformat())
    job.heartbeat_at = now()
    return len(rows)


def _upsert(db, job, offer, r):
    sha = input_sha(offer)
    existing = db.execute(select(RecognitionResult).where(
        RecognitionResult.source == (offer.get("source") or "aleto"), RecognitionResult.catalogue == (offer.get("catalogue") or ""),
        RecognitionResult.source_id == str(offer.get("article")), RecognitionResult.version_key == r["version_key"])).scalar_one_or_none()
    if existing and existing.input_sha == sha:
        return existing
    row = existing or RecognitionResult(source=offer.get("source") or "aleto", catalogue=offer.get("catalogue") or "",
                                        source_id=str(offer.get("article")), version_key=r["version_key"])
    oem_entries = r["oem"]["entries"]
    row.input_sha, row.engine_version, row.job_id = sha, r["versions"]["engine"], job.id
    row.manufacturer, row.model = (offer.get("manufacturer") or "")[:60], (offer.get("model") or "")[:80]
    row.title, row.oem_raw = offer.get("title") or "", (offer.get("oem") or "")[:120]
    row.oem_key = oem_entries[0]["key"][:120] if oem_entries else ""
    row.type_status, row.type_id, row.type_name = r["type"]["status"], r["type"].get("type_id"), r["type"].get("name")
    row.oem_status, row.attribute_status = r["oem"]["status"], r["attributes"]["status"]
    row.compatibility_status, row.master_status = r["compatibility"]["status"], r["master"]["status"]
    row.side, row.position = r["attributes"]["side"], r["attributes"]["position"]
    row.result, row.created_at = r, now()
    if not existing:
        db.add(row)
    return row


def _finish(db, job):
    job.state, job.stage, job.finished_at, job.heartbeat_at = "completed", "completed", now(), now()
    audit.record(db, category="system_operation", operation="job.complete", entity_type="recognition_job", entity_id=job.id,
                 actor_id="recognition-worker", actor_type="SYSTEM", new=dict(processed=job.processed, succeeded=job.succeeded,
                 conflicts=job.conflicts, errors=job.errors, type_status=job.report.get("type_status")), job_id=job.id,
                 correlation_id=job.correlation_id, algorithm_version=job.engine_version)


def recover(db):
    """After a restart: a job left 'running' with an old heartbeat goes back to the queue and continues after its checkpoint."""
    stale = db.execute(select(RecognitionJob).where(RecognitionJob.state == "running")).scalars().all()
    n = 0
    for job in stale:
        if not job.heartbeat_at or now() - job.heartbeat_at > STALE:
            job.state, job.stage = "queued", "recovered"
            audit.record(db, category="system_operation", operation="job.recover", entity_type="recognition_job", entity_id=job.id,
                         actor_id="recognition-worker", actor_type="SYSTEM", reason="heartbeat older than %s" % STALE,
                         job_id=job.id, correlation_id=job.correlation_id, algorithm_version=job.engine_version)
            n += 1
    return n


def run_once(session_factory):
    """Claim the oldest runnable job and process one step. True when work was done."""
    with session_factory() as db:
        q = select(RecognitionJob).where(RecognitionJob.state.in_(("queued", "running"))).order_by(RecognitionJob.created_at).limit(1)
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update(skip_locked=True)
        job = db.execute(q).scalar_one_or_none()
        if not job:
            return False
        try:
            n = step(db, job)
            db.commit()
            return n > 0
        except Exception as exc:
            db.rollback()
            job = db.get(RecognitionJob, job.id)
            job.attempts += 1
            job.error = str(exc)[:2000]
            if job.attempts >= MAX_ATTEMPTS:
                job.state, job.stage, job.finished_at = "failed", "failed", now()
                audit.record(db, category="system_operation", operation="job.fail", entity_type="recognition_job", entity_id=job.id,
                             actor_id="recognition-worker", actor_type="SYSTEM", status="error", error=str(exc), job_id=job.id,
                             correlation_id=job.correlation_id, algorithm_version=job.engine_version)
            db.commit()
            log.exception("recognition job step failed")
            return False


def enabled():
    from app.config import is_staging
    return is_staging() and os.getenv("WAREHOUSE_RECOGNITION_WORKER_ENABLED", "false").lower() == "true"


def start_worker():
    """At most one daemon thread; off unless explicitly enabled on staging."""
    if not enabled():
        return None, None
    from sqlalchemy.orm import Session
    from app.db import engine as db_engine

    stop = threading.Event()

    def factory():
        return Session(db_engine())

    def loop():
        with factory() as db:
            recover(db)
            db.commit()
        while not stop.is_set():
            worked = run_once(factory)
            stop.wait(STEP_PAUSE if worked else 15)

    t = threading.Thread(target=loop, name="recognition-worker", daemon=True)
    t.start()
    return stop, t
