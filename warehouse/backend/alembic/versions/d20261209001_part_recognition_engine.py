"""Part Recognition Engine 2.0 (CP-01): jobs, results, proposals, change batches, overlay, rules, decisions, metrics, audit,
and the OEM First tables (CP-01.7): OEM registry, its history, catalogue sources with their terms, lookup log (cost control).

Global platform tables: no account column, no stock, no prices of a workspace. The audit table is append-only at the
database layer (UPDATE/DELETE raise), as the Warehouse operations journal already is.
"""
from alembic import op
import sqlalchemy as sa

revision = "d20261209001"
down_revision = "d20261206001"

BIG = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _in(column, values):
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


def upgrade():
    from app.models.recognition import (ACTOR_TYPES, AUDIT_CATEGORIES, BATCH_STATES, JOB_MODES, JOB_STATES, OEM_LOOKUP_STATES,
                                        OEM_REGISTRY_STATUSES, OEM_SOURCE_ACCESS, PROPOSAL_KINDS, PROPOSAL_STATES, RESULT_STATUSES)
    ts = lambda name, nullable=False: sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)
    op.create_table(
        "recognition_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(120), nullable=False, unique=True),
        sa.Column("mode", sa.String(30), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("source", sa.String(40), nullable=False, server_default="market_evidence"),
        sa.Column("filters", sa.JSON(), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("actor_type", sa.String(10), nullable=False, server_default="USER"),
        ts("created_at"), ts("started_at", True), ts("finished_at", True), ts("heartbeat_at", True),
        sa.Column("stage", sa.String(40), nullable=False, server_default="queued"),
        sa.Column("total", sa.Integer(), nullable=True),
        *[sa.Column(c, sa.Integer(), nullable=False, server_default="0") for c in ("processed", "succeeded", "conflicts", "errors", "attempts")],
        sa.Column("checkpoint", sa.JSON(), nullable=False),
        sa.Column("engine_version", sa.String(60), nullable=False),
        sa.Column("version_key", sa.String(32), nullable=False),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("state", JOB_STATES), name="ck_recognition_job_state"),
        sa.CheckConstraint(_in("mode", JOB_MODES), name="ck_recognition_job_mode"),
        sa.CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_recognition_job_actor"),
    )
    op.create_index("ix_recognition_jobs_state", "recognition_jobs", ["state", "created_at"])
    op.create_table(
        "recognition_results",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("catalogue", sa.String(120), nullable=False, server_default=""),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("input_sha", sa.String(64), nullable=False),
        sa.Column("version_key", sa.String(32), nullable=False),
        sa.Column("engine_version", sa.String(60), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("manufacturer", sa.String(60), nullable=False, server_default=""),
        sa.Column("model", sa.String(80), nullable=False, server_default=""),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("oem_raw", sa.String(120), nullable=False, server_default=""),
        sa.Column("oem_key", sa.String(120), nullable=False, server_default=""),
        sa.Column("type_status", sa.String(20), nullable=False),
        sa.Column("type_id", sa.String(36), nullable=True),
        sa.Column("type_name", sa.String(200), nullable=True),
        *[sa.Column(c, sa.String(20), nullable=False) for c in ("oem_status", "attribute_status", "compatibility_status", "master_status")],
        sa.Column("side", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("position", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("result", sa.JSON(), nullable=False),
        ts("created_at"),
        sa.UniqueConstraint("source", "catalogue", "source_id", "version_key", name="uq_recognition_result_row_version"),
        sa.CheckConstraint(_in("type_status", RESULT_STATUSES), name="ck_recognition_result_type_status"),
    )
    op.create_index("ix_recognition_results_status", "recognition_results", ["version_key", "type_status"])
    op.create_index("ix_recognition_results_job_id", "recognition_results", ["job_id"])
    op.create_index("ix_recognition_results_oem_key", "recognition_results", ["oem_key"])
    op.create_index("ix_recognition_results_type_id", "recognition_results", ["type_id"])
    op.create_table(
        "recognition_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("support", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(20), nullable=False, server_default="proposed"),
        sa.Column("batch_id", sa.String(36), nullable=True),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        ts("created_at"),
        sa.Column("decided_by", sa.String(64), nullable=True),
        ts("decided_at", True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.UniqueConstraint("kind", "key", name="uq_recognition_proposal_kind_key"),
        sa.CheckConstraint(_in("kind", PROPOSAL_KINDS), name="ck_recognition_proposal_kind"),
        sa.CheckConstraint(_in("state", PROPOSAL_STATES), name="ck_recognition_proposal_state"),
    )
    op.create_index("ix_recognition_proposals_batch_id", "recognition_proposals", ["batch_id"])
    op.create_table(
        "recognition_change_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False, server_default="prepared"),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("diff", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        ts("created_at"),
        sa.Column("approved_by", sa.String(64), nullable=True),
        ts("approved_at", True), ts("applied_at", True), ts("rolled_back_at", True),
        sa.Column("engine_version", sa.String(60), nullable=False),
        sa.CheckConstraint(_in("state", BATCH_STATES), name="ck_recognition_batch_state"),
    )
    op.create_table(
        "recognition_catalogue_overlay",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        ts("created_at"), ts("reverted_at", True),
    )
    op.create_index("ix_recognition_catalogue_overlay_batch_id", "recognition_catalogue_overlay", ["batch_id"])
    op.create_index("ix_recognition_overlay_key", "recognition_catalogue_overlay", ["kind", "key", "active"])
    op.create_table(
        "recognition_rule_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("version", sa.String(80), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("author", sa.String(64), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("tests", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        ts("created_at"),
        sa.UniqueConstraint("kind", "name", "version", name="uq_recognition_rule_version"),
    )
    op.create_table(
        "recognition_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("type_id", sa.String(36), nullable=True),
        sa.Column("type_name", sa.String(200), nullable=True),
        sa.Column("verdict", sa.String(20), nullable=False),
        sa.Column("basis", sa.String(20), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        ts("created_at"),
        sa.CheckConstraint("verdict IN ('confirmed','rejected')", name="ck_recognition_decision_verdict"),
        sa.CheckConstraint("basis IN ('human','catalogue')", name="ck_recognition_decision_basis"),
    )
    op.create_index("ix_recognition_decisions_key", "recognition_decisions", ["key"])
    op.create_table(
        "recognition_metrics",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        ts("computed_at"),
        sa.Column("metric", sa.String(80), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.Column("numerator", BIG, nullable=False),
        sa.Column("denominator", BIG, nullable=False),
        sa.Column("value", sa.Float(), nullable=True),
        sa.Column("sample", sa.String(200), nullable=False),
        sa.Column("version_key", sa.String(32), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
    )
    op.create_index("ix_recognition_metrics_metric", "recognition_metrics", ["metric", "computed_at"])
    op.create_table(
        "recognition_audit_events",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(36), nullable=False, unique=True),
        ts("occurred_at"),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("actor_type", sa.String(10), nullable=False),
        sa.Column("actor_role", sa.String(40), nullable=False, server_default=""),
        sa.Column("operation", sa.String(60), nullable=False),
        sa.Column("entity_type", sa.String(40), nullable=False),
        sa.Column("entity_id", sa.String(200), nullable=False),
        sa.Column("old_value", sa.JSON(), nullable=True),
        sa.Column("new_value", sa.JSON(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("evidence_source", sa.String(120), nullable=False, server_default=""),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("batch_id", sa.String(36), nullable=True),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        sa.Column("algorithm_version", sa.String(60), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("result", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("category", AUDIT_CATEGORIES), name="ck_recognition_audit_category"),
        sa.CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_recognition_audit_actor_type"),
    )
    op.create_index("ix_recognition_audit_time", "recognition_audit_events", ["occurred_at"])
    op.create_index("ix_recognition_audit_entity", "recognition_audit_events", ["entity_type", "entity_id"])
    op.create_index("ix_recognition_audit_events_job_id", "recognition_audit_events", ["job_id"])
    op.create_index("ix_recognition_audit_events_batch_id", "recognition_audit_events", ["batch_id"])
    op.create_table(
        "recognition_oem_registry",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(120), nullable=False, unique=True),
        sa.Column("scope", sa.String(30), nullable=False),
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("raw", sa.JSON(), nullable=False),
        sa.Column("catalog_name", sa.String(300), nullable=True),
        sa.Column("uk_name", sa.String(300), nullable=True),
        sa.Column("type_id", sa.String(36), nullable=True),
        sa.Column("type_name", sa.String(200), nullable=True),
        sa.Column("category", sa.String(120), nullable=True),
        sa.Column("subcategory", sa.String(120), nullable=True),
        sa.Column("attributes", sa.JSON(), nullable=False),
        sa.Column("replacements", sa.JSON(), nullable=False),
        sa.Column("applications", sa.JSON(), nullable=False),
        sa.Column("images", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("lookup_state", sa.String(20), nullable=False),
        sa.Column("lookup_attempts", sa.Integer(), nullable=False, server_default="0"),
        ts("last_lookup_at", True),
        sa.Column("offers", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        ts("created_at"),
        ts("updated_at"),
        sa.CheckConstraint(_in("status", OEM_REGISTRY_STATUSES), name="ck_recognition_oem_registry_status"),
        sa.CheckConstraint(_in("lookup_state", OEM_LOOKUP_STATES), name="ck_recognition_oem_registry_lookup"),
    )
    op.create_index("ix_recognition_oem_registry_code", "recognition_oem_registry", ["code"])
    op.create_index("ix_recognition_oem_registry_status", "recognition_oem_registry", ["status", "lookup_state"])
    op.create_table(
        "recognition_oem_registry_history",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("old_value", sa.JSON(), nullable=True),
        sa.Column("new_value", sa.JSON(), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        ts("created_at"),
    )
    op.create_index("ix_recognition_oem_registry_history_key", "recognition_oem_registry_history", ["key"])
    op.create_table(
        "recognition_oem_sources",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("access", sa.String(20), nullable=False),
        sa.Column("paid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cost_per_request", sa.Float(), nullable=False, server_default="0"),
        sa.Column("automated_allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reuse_allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("rate_per_minute", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("terms", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.String(80), nullable=False, server_default=""),
        ts("updated_at"),
        sa.CheckConstraint(_in("access", OEM_SOURCE_ACCESS), name="ck_recognition_oem_source_access"),
    )
    op.create_table(
        "recognition_oem_lookups",
        sa.Column("id", BIG, primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("source_id", sa.String(40), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("cost", sa.Float(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("job_id", sa.String(36), nullable=True),
        ts("created_at"),
    )
    op.create_index("ix_recognition_oem_lookups_key", "recognition_oem_lookups", ["key"])
    op.create_index("ix_recognition_oem_lookups_source_id", "recognition_oem_lookups", ["source_id"])
    op.create_index("ix_recognition_oem_lookups_time", "recognition_oem_lookups", ["created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION recognition_reject_audit_change() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Recognition audit history is append-only'; END; $$""")
        op.execute("CREATE TRIGGER immutable_recognition_audit BEFORE UPDATE OR DELETE ON recognition_audit_events "
                   "FOR EACH ROW EXECUTE FUNCTION recognition_reject_audit_change()")
        op.execute("CREATE TRIGGER immutable_recognition_audit_truncate BEFORE TRUNCATE ON recognition_audit_events "
                   "FOR EACH STATEMENT EXECUTE FUNCTION recognition_reject_audit_change()")
        op.execute("CREATE TRIGGER immutable_recognition_oem_history BEFORE UPDATE OR DELETE ON recognition_oem_registry_history "
                   "FOR EACH ROW EXECUTE FUNCTION recognition_reject_audit_change()")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS immutable_recognition_oem_history ON recognition_oem_registry_history")
        op.execute("DROP TRIGGER IF EXISTS immutable_recognition_audit_truncate ON recognition_audit_events")
        op.execute("DROP TRIGGER IF EXISTS immutable_recognition_audit ON recognition_audit_events")
        op.execute("DROP FUNCTION IF EXISTS recognition_reject_audit_change()")
    for t in ("recognition_oem_lookups", "recognition_oem_sources", "recognition_oem_registry_history", "recognition_oem_registry",
              "recognition_audit_events", "recognition_metrics", "recognition_decisions", "recognition_rule_versions",
              "recognition_catalogue_overlay", "recognition_change_batches", "recognition_proposals", "recognition_results",
              "recognition_jobs"):
        op.drop_table(t)
