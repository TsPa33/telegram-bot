"""Part Recognition Engine 2.0 storage (platform level, no account column: global catalogue data only).

No table here references stock, prices of a workspace, customers or billing. Results are stored apart from the live
catalogues; a change reaches the catalogue only through an approved change batch into recognition_catalogue_overlay,
which can be rolled back without touching stock history or prices.
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, CheckConstraint, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

JOB_STATES = ("queued", "running", "paused", "cancelling", "cancelled", "completed", "failed")
JOB_MODES = ("analyse", "sample", "full", "reprocess_unresolved", "reprocess_conflicts", "new_data", "compare_versions",
             "prepare_batch")
RESULT_STATUSES = ("VERIFIED", "HIGH_CONFIDENCE", "CANDIDATE", "AMBIGUOUS", "CONFLICT", "UNRESOLVED", "REJECTED")
PROPOSAL_KINDS = ("new_type", "synonym", "attribute", "oem_link", "merge_duplicates", "rule", "rollback_conflict")
PROPOSAL_STATES = ("proposed", "approved", "rejected", "applied", "rolled_back")
BATCH_STATES = ("prepared", "approved", "rejected", "applied", "rolled_back")
AUDIT_CATEGORIES = ("technical", "decision", "data_change", "admin_action", "system_operation")
ACTOR_TYPES = ("USER", "SYSTEM", "SERVICE")


def _in(column, values):
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


class RecognitionJob(Base):
    __tablename__ = "recognition_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    mode: Mapped[str] = mapped_column(String(30))
    state: Mapped[str] = mapped_column(String(20), default="queued")
    source: Mapped[str] = mapped_column(String(40), default="market_evidence")
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(64))
    actor_type: Mapped[str] = mapped_column(String(10), default="USER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stage: Mapped[str] = mapped_column(String(40), default="queued")
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    processed: Mapped[int] = mapped_column(Integer, default=0)
    succeeded: Mapped[int] = mapped_column(Integer, default=0)
    conflicts: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    checkpoint: Mapped[dict] = mapped_column(JSON, default=dict)     # last processed (catalogue, article) + counters
    engine_version: Mapped[str] = mapped_column(String(60))
    version_key: Mapped[str] = mapped_column(String(32))
    correlation_id: Mapped[str] = mapped_column(String(36))
    report: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (CheckConstraint(_in("state", JOB_STATES), name="ck_recognition_job_state"),
                      CheckConstraint(_in("mode", JOB_MODES), name="ck_recognition_job_mode"),
                      CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_recognition_job_actor"),
                      Index("ix_recognition_jobs_state", "state", "created_at"))


class RecognitionResult(Base):
    """One decision per (source row, algorithm version). Re-running the same version overwrites nothing: it is idempotent."""
    __tablename__ = "recognition_results"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(40))
    catalogue: Mapped[str] = mapped_column(String(120), default="")
    source_id: Mapped[str] = mapped_column(String(64))
    input_sha: Mapped[str] = mapped_column(String(64))
    version_key: Mapped[str] = mapped_column(String(32))
    engine_version: Mapped[str] = mapped_column(String(60))
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    manufacturer: Mapped[str] = mapped_column(String(60), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(Text)
    oem_raw: Mapped[str] = mapped_column(String(120), default="")
    oem_key: Mapped[str] = mapped_column(String(120), default="", index=True)
    type_status: Mapped[str] = mapped_column(String(20))
    type_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    type_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    oem_status: Mapped[str] = mapped_column(String(20))
    attribute_status: Mapped[str] = mapped_column(String(20))
    compatibility_status: Mapped[str] = mapped_column(String(20))
    master_status: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(20), default="unknown")
    position: Mapped[str] = mapped_column(String(20), default="unknown")
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("source", "catalogue", "source_id", "version_key", name="uq_recognition_result_row_version"),
                      Index("ix_recognition_results_status", "version_key", "type_status"),
                      CheckConstraint(_in("type_status", RESULT_STATUSES), name="ck_recognition_result_type_status"))


class RecognitionProposal(Base):
    __tablename__ = "recognition_proposals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    key: Mapped[str] = mapped_column(String(200))               # stable identity of what is proposed (dedupe)
    payload: Mapped[dict] = mapped_column(JSON)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    support: Mapped[int] = mapped_column(Integer, default=0)    # distinct listings behind it (not a probability)
    state: Mapped[str] = mapped_column(String(20), default="proposed")
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_recognition_proposal_kind_key"),
                      CheckConstraint(_in("kind", PROPOSAL_KINDS), name="ck_recognition_proposal_kind"),
                      CheckConstraint(_in("state", PROPOSAL_STATES), name="ck_recognition_proposal_state"))


class RecognitionChangeBatch(Base):
    __tablename__ = "recognition_change_batches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default="prepared")
    title: Mapped[str] = mapped_column(String(200))
    diff: Mapped[dict] = mapped_column(JSON)                    # add / change / reject / conflicts / dependencies
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    engine_version: Mapped[str] = mapped_column(String(60))
    __table_args__ = (CheckConstraint(_in("state", BATCH_STATES), name="ck_recognition_batch_state"),)


class RecognitionCatalogueOverlay(Base):
    """Controlled catalogue additions from applied batches (synonyms, OEM links, attribute refinements, new types).

    Readers take only active rows. Rollback deactivates the rows of one batch; it never deletes them and never touches
    stock, movements, workspace prices or rows a later batch changed (those become a rollback_conflict proposal)."""
    __tablename__ = "recognition_catalogue_overlay"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    key: Mapped[str] = mapped_column(String(200))
    value: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (Index("ix_recognition_overlay_key", "kind", "key", "active"),)


class RecognitionRuleVersion(Base):
    __tablename__ = "recognition_rule_versions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))               # lexicon | equivalents | guards | engine | rule
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(80))
    sha256: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(64))
    rationale: Mapped[str] = mapped_column(Text)
    tests: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("kind", "name", "version", name="uq_recognition_rule_version"),)


class RecognitionDecision(Base):
    """Feedback Engine: confirmed knowledge. Only human or catalogue confirmations; automatic results never land here."""
    __tablename__ = "recognition_decisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), index=True)   # scope:code, or phrase:<folded title>
    type_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    type_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    verdict: Mapped[str] = mapped_column(String(20))            # confirmed | rejected
    basis: Mapped[str] = mapped_column(String(20))              # human | catalogue
    actor: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint("verdict IN ('confirmed','rejected')", name="ck_recognition_decision_verdict"),
                      CheckConstraint("basis IN ('human','catalogue')", name="ck_recognition_decision_basis"))


class RecognitionMetric(Base):
    __tablename__ = "recognition_metrics"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    metric: Mapped[str] = mapped_column(String(80))
    definition: Mapped[str] = mapped_column(Text)
    numerator: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    denominator: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    value: Mapped[float | None] = mapped_column(nullable=True)
    sample: Mapped[str] = mapped_column(String(200))
    version_key: Mapped[str] = mapped_column(String(32))
    scope: Mapped[dict] = mapped_column(JSON, default=dict)
    __table_args__ = (Index("ix_recognition_metrics_metric", "metric", "computed_at"),)


class RecognitionAuditEvent(Base):
    """Append-only history (UPDATE/DELETE rejected by a trigger on PostgreSQL). No secrets are ever written here."""
    __tablename__ = "recognition_audit_events"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_type: Mapped[str] = mapped_column(String(10))
    actor_role: Mapped[str] = mapped_column(String(40), default="")
    operation: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(200))
    old_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence_source: Mapped[str] = mapped_column(String(120), default="")
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    correlation_id: Mapped[str] = mapped_column(String(36))
    algorithm_version: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(20))
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (CheckConstraint(_in("category", AUDIT_CATEGORIES), name="ck_recognition_audit_category"),
                      CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_recognition_audit_actor_type"),
                      Index("ix_recognition_audit_time", "occurred_at"),
                      Index("ix_recognition_audit_entity", "entity_type", "entity_id"))


# ---------------------------------------------------------------------------------------------------------------- OEM First
OEM_REGISTRY_STATUSES = ("CONFIRMED", "CATALOGUE", "CANDIDATE", "CONFLICT", "UNRESOLVED", "REJECTED")
OEM_LOOKUP_STATES = ("queued", "done", "not_found", "failed", "blocked")
OEM_SOURCE_ACCESS = ("stored", "owned_live", "shop_card", "external_manual", "human")


class RecognitionOemRegistry(Base):
    """CarPot OEM Registry: catalogue facts about one manufacturer-scoped OEM, reused by every offer and every client.

    A record is a fact about the NUMBER (name, function, replacements, applications as a source states them); it is never a
    verified fitment for a VIN or a modification. Every change goes to recognition_oem_registry_history and the audit log."""
    __tablename__ = "recognition_oem_registry"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)          # SCOPE:CODE
    scope: Mapped[str] = mapped_column(String(30))
    code: Mapped[str] = mapped_column(String(80), index=True)
    raw: Mapped[list] = mapped_column(JSON, default=list)               # spellings seen in sources
    catalog_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    uk_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    type_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    type_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    category: Mapped[str | None] = mapped_column(String(120), nullable=True)
    subcategory: Mapped[str | None] = mapped_column(String(120), nullable=True)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    replacements: Mapped[list] = mapped_column(JSON, default=list)
    applications: Mapped[list] = mapped_column(JSON, default=list)
    images: Mapped[list] = mapped_column(JSON, default=list)            # metadata only
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="UNRESOLVED")
    reason: Mapped[str] = mapped_column(Text, default="")
    lookup_state: Mapped[str] = mapped_column(String(20), default="queued")
    lookup_attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_lookup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    offers: Mapped[int] = mapped_column(Integer, default=0)             # listings carrying the number (demand)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint(_in("status", OEM_REGISTRY_STATUSES), name="ck_recognition_oem_registry_status"),
                      CheckConstraint(_in("lookup_state", OEM_LOOKUP_STATES), name="ck_recognition_oem_registry_lookup"),
                      Index("ix_recognition_oem_registry_status", "status", "lookup_state"))


class RecognitionOemRegistryHistory(Base):
    """Every revision of a registry record (old and new value, who, why). Append-only like the audit log."""
    __tablename__ = "recognition_oem_registry_history"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    old_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[dict] = mapped_column(JSON)
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RecognitionOemSource(Base):
    """A catalogue source the registry may use, with its terms: cost, automated access, reuse. Disabled = never queried."""
    __tablename__ = "recognition_oem_sources"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    access: Mapped[str] = mapped_column(String(20))
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_per_request: Mapped[float] = mapped_column(default=0.0)
    automated_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    reuse_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    rate_per_minute: Mapped[int] = mapped_column(Integer, default=0)
    terms: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[str] = mapped_column(String(80), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint(_in("access", OEM_SOURCE_ACCESS), name="ck_recognition_oem_source_access"),)


class RecognitionOemLookup(Base):
    """One request to one source for one OEM: outcome, duration, cost. The basis of cost control and of 'never twice'."""
    __tablename__ = "recognition_oem_lookups"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), index=True)
    source_id: Mapped[str] = mapped_column(String(40), index=True)
    outcome: Mapped[str] = mapped_column(String(20))                   # found | not_found | error | blocked | skipped_cached
    cost: Mapped[float] = mapped_column(default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_recognition_oem_lookups_time", "created_at"),)
