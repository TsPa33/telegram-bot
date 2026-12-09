"""Writes to the OEM Registry: one place, always with history (recognition_oem_registry_history) and an audit event.

  * upsert(): add or merge evidence of one OEM; evidence of the same (source, ref) is replaced, never duplicated; the entry is
    re-decided (registry.decide) and a history row with the old and new value is written only when something changed;
  * human_decision(): an administrator confirms or rejects the function of a number; it becomes a RecognitionDecision
    (Feedback Engine) AND human evidence of the entry, so the very next run of the engine uses it;
  * record_lookup(): one request to one source (outcome, cost, duration) for cost control; a source is asked about a number
    again only when its lookup is re-queued explicitly.
Nothing here touches stock, prices, billing or the Master Catalogue tables.
"""
from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import select

from app.models.recognition import (RecognitionDecision, RecognitionOemLookup, RecognitionOemRegistry as Row,
                                    RecognitionOemRegistryHistory as History, RecognitionOemSource)
from app.recognition import audit, oem as oemlib
from app.recognition.engine import ENGINE_VERSION
from app.recognition.knowledge import entry_from_row
from app.recognition.registry import Evidence, RegistryEntry, decide

FIELDS = ("raw", "catalog_name", "uk_name", "type_id", "type_name", "category", "subcategory", "attributes", "replacements",
          "applications", "images", "evidence", "status", "reason")
# Sources known on 2026-12-09 (CP-01.7 source audit). Disabled unless automated access and reuse are allowed.
DEFAULT_SOURCES = (
    dict(id="oracle_tecdoc", name="Oracle TecDoc (td1q2018, власна копія, read-only адаптер)", access="owned_live", paid=False,
         automated_allowed=True, reuse_allowed=True, enabled=False, rate_per_minute=60,
         terms="Власна копія; доступ через приватний адаптер. Вмикати після перевірки навантаження сервера Oracle. Ліцензію на "
               "комерційне показування даних підтверджує власник."),
    dict(id="oracle_exports", name="Збережені експорти Oracle (7 модифікацій)", access="stored", automated_allowed=True,
         reuse_allowed=True, enabled=True, terms="Локальні файли, без мережевих запитів."),
    dict(id="partsbond_epc", name="Збережені відповіді PartsBond EPC (Volvo XC90 II)", access="stored", automated_allowed=True,
         reuse_allowed=True, enabled=True, terms="Уже придбані дані; повторні платні запити заборонені."),
    dict(id="aleto_card", name="Картки Aleto (поле «Назва в каталозі», сумісність)", access="shop_card", automated_allowed=True,
         reuse_allowed=False, enabled=False, rate_per_minute=20,
         terms="robots.txt не забороняє /ua/detail/. Масовий повторний парсинг заборонений власником; повторне використання "
               "даних — лише після погодження з власником / Aleto."),
    dict(id="fcp_euro", name="FCP Euro", access="external_manual", automated_allowed=False, reuse_allowed=False, enabled=False,
         terms="Умови використання забороняють роботів і комерційне повторне використання; robots.txt забороняє ?keywords=. "
               "Лише ручна довідка."),
    dict(id="skandix", name="Skandix", access="external_manual", automated_allowed=False, reuse_allowed=False, enabled=False,
         terms="Пошук заборонений robots.txt; WAF повертає 403. Лише ручна довідка."),
    dict(id="bildelsbasen", name="Bildelsbasen", access="external_manual", automated_allowed=False, reuse_allowed=False, enabled=False,
         terms="robots.txt: Disallow: / для загальних агентів, ai-input=no. Лише ручна довідка."),
    dict(id="volvopartsgiant", name="VolvoPartsGiant", access="external_manual", automated_allowed=False, reuse_allowed=False,
         enabled=False, terms="Пошук за URL недоступний (404), умов автоматизованого доступу не знайдено. Лише ручна довідка."),
    dict(id="human", name="Рішення адміністратора CarPot", access="human", automated_allowed=True, reuse_allowed=True, enabled=True,
         terms="Підтвердження в CRM; кожне рішення в журналі аудиту."),
)


def now():
    return datetime.now(timezone.utc)


def _snapshot(row):
    return {f: getattr(row, f) for f in FIELDS} if row else None


def ensure_sources(db):
    have = {s.id for s in db.execute(select(RecognitionOemSource)).scalars()}
    for s in DEFAULT_SOURCES:
        if s["id"] not in have:
            db.add(RecognitionOemSource(**s, updated_at=now()))


def get_entry(db, key):
    row = db.execute(select(Row).where(Row.key == key)).scalar_one_or_none()
    return row, (entry_from_row(row) if row else None)


def upsert(db, entry: RegistryEntry, *, actor, reason="", offers=None, lookup_state=None):
    """Merge `entry` (its evidence and catalogue facts) into the stored record of the same key."""
    row, current = get_entry(db, entry.key)
    old = _snapshot(row)
    if current is None:
        current = RegistryEntry(key=entry.key, scope=entry.scope, code=entry.code)
    for ev in entry.evidence:
        current.evidence = [x for x in current.evidence if not (x.source == ev.source and x.ref == ev.ref)] + [ev]
    for f in ("catalog_name", "uk_name", "category", "subcategory"):
        if getattr(entry, f):
            setattr(current, f, getattr(entry, f))
    current.raw = sorted(set(current.raw) | set(entry.raw))
    for f in ("replacements", "applications", "images"):
        merged = list(getattr(current, f))
        for item in getattr(entry, f):
            if item not in merged:
                merged.append(item)
        setattr(current, f, merged)
    current.attributes = dict(current.attributes, **entry.attributes)
    decide(current)
    from app.services.canonical_rules import TYPES
    by_name = {t["name"]: tid for tid, t in TYPES.items()}
    current.type_id = by_name.get(current.type_name or "")
    values = dict(raw=current.raw, catalog_name=current.catalog_name, uk_name=current.uk_name, type_id=current.type_id,
                  type_name=current.type_name, category=current.category, subcategory=current.subcategory, attributes=current.attributes,
                  replacements=current.replacements, applications=current.applications, images=current.images,
                  evidence=[asdict(e) for e in current.evidence], status=current.status, reason=current.reason)
    if row is None:
        row = Row(key=entry.key, scope=entry.scope, code=entry.code, created_at=now(), updated_at=now(), revision=0, lookup_attempts=0,
                  offers=0, lookup_state="queued")
        db.add(row)
    changed = old != values
    for f, v in values.items():
        setattr(row, f, v)
    if offers is not None:
        row.offers = offers
    if lookup_state:
        row.lookup_state = lookup_state
    if changed:
        row.revision = (row.revision or 0) + 1
        row.updated_at = now()
        db.add(History(key=row.key, revision=row.revision, old_value=old, new_value=values, actor=str(actor)[:64], reason=reason[:4000],
                       created_at=now()))
        audit.record(db, category="data_change", operation="oem_registry.upsert", entity_type="oem_registry", entity_id=row.key,
                     actor_id=actor, actor_type="USER" if actor not in ("recognition-worker", "registry-seed") else "SYSTEM",
                     old=dict(status=(old or {}).get("status"), type_name=(old or {}).get("type_name")),
                     new=dict(status=row.status, type_name=row.type_name, sources=sorted({e.source for e in current.evidence})),
                     reason=reason, algorithm_version=ENGINE_VERSION)
    return row, changed


def human_decision(db, key, verdict, type_name, *, actor, role="", reason=""):
    """A person confirms (type_name) or rejects a number. Feeds the engine through recognition_decisions and the registry."""
    if verdict not in ("confirmed", "rejected"):
        raise ValueError(verdict)
    scope, _, code = key.partition(":")
    if not scope or not code:
        raise ValueError("key must be SCOPE:CODE")
    code = oemlib.code_of(code)
    key = f"{scope}:{code}"
    d = RecognitionDecision(id=str(uuid.uuid4()), key=key, type_id=None, type_name=type_name if verdict == "confirmed" else None,
                            verdict=verdict, basis="human", actor=str(actor)[:64], evidence=dict(reason=reason), created_at=now())
    db.add(d)
    for prev in db.execute(select(RecognitionDecision).where(RecognitionDecision.key == key, RecognitionDecision.revoked.is_(False),
                                                             RecognitionDecision.id != d.id)).scalars():
        prev.revoked = True       # the latest decision on a number replaces the earlier ones (kept, marked revoked)
    entry = RegistryEntry(key=key, scope=scope, code=code,
                          evidence=[Evidence(source="human", ref=d.id, name=type_name, type_name=type_name if verdict == "confirmed" else None,
                                             mapping="decision", retrieved_at=now().isoformat(timespec="seconds"))])
    row, current = get_entry(db, key)
    if current:   # only the newest human evidence counts
        current_h = [e for e in current.evidence if e.source == "human"]
        if current_h:
            row.evidence = [e for e in (row.evidence or []) if e.get("source") != "human"]
    row, _ = upsert(db, entry, actor=actor, reason=reason or f"decision {verdict}")
    audit.record(db, category="decision", operation="oem_registry." + verdict, entity_type="oem_registry", entity_id=key, actor_id=actor,
                 actor_role=role, new=dict(type_name=type_name, decision=d.id), reason=reason, evidence_source="human",
                 algorithm_version=ENGINE_VERSION)
    return d, row


def record_lookup(db, key, source_id, outcome, *, cost=0.0, duration_ms=0, job_id=None):
    db.add(RecognitionOemLookup(key=key, source_id=source_id, outcome=outcome, cost=cost, duration_ms=duration_ms, job_id=job_id,
                                created_at=now()))
