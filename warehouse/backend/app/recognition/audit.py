"""Audit Engine: append-only events for decisions, data changes, administrator actions and system operations.

Technical logs stay in the Python logger (rotated by the host); this table keeps the history that must survive.
Secrets never reach it: values are passed through `redact` before writing.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from app.models.recognition import RecognitionAuditEvent

SECRET_KEY = re.compile(r"(pass(word)?|secret|token|api[_-]?key|private[_-]?key|authorization|cookie|session)", re.I)
SECRET_VALUE = re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk|pk|rk)_[A-Za-z0-9]{16,}\b|\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+)")
RETENTION = dict(
    audit_events="kept without time limit; never edited or deleted by the application (database trigger)",
    technical_logs="host log rotation (12 weeks on Debian, Railway retention on staging); not stored here",
    results="kept per algorithm version; superseded versions may be archived by an approved maintenance job, never the audit",
)


def redact(value):
    if isinstance(value, dict):
        return {k: ("[redacted]" if SECRET_KEY.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and SECRET_VALUE.search(value):
        return SECRET_VALUE.sub("[redacted]", value)
    return value


def record(db, *, category, operation, entity_type, entity_id, actor_id, actor_type="USER", actor_role="", old=None, new=None,
           reason="", evidence_source="", job_id=None, batch_id=None, correlation_id=None, algorithm_version="", status="ok",
           result="", error=None):
    event = RecognitionAuditEvent(
        event_id=str(uuid.uuid4()), occurred_at=datetime.now(timezone.utc), category=category, actor_id=str(actor_id)[:64],
        actor_type=actor_type, actor_role=actor_role[:40], operation=operation[:60], entity_type=entity_type[:40],
        entity_id=str(entity_id)[:200], old_value=redact(old), new_value=redact(new), reason=str(redact(reason))[:4000],
        evidence_source=evidence_source[:120], job_id=job_id, batch_id=batch_id, correlation_id=correlation_id or str(uuid.uuid4()),
        algorithm_version=algorithm_version[:60], status=status[:20], result=str(redact(result))[:4000],
        error=str(redact(error))[:4000] if error else None)
    db.add(event)
    return event
