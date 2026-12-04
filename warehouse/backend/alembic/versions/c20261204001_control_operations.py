"""Isolated staff operation receipts and explicit staging fixture markers."""

from alembic import op
import sqlalchemy as sa

revision = "c20261204001"
down_revision = "a20261203001"


def upgrade():
    op.create_table(
        "control_request_nonces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_control_nonces_expiry", "control_request_nonces", ["expires_at"])
    op.create_table(
        "control_operation_receipts",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("response", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("""
        CREATE FUNCTION reject_control_receipt_change() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Control receipt is immutable'; END; $$
    """)
    op.execute("""
        CREATE TRIGGER immutable_control_receipt BEFORE UPDATE OR DELETE ON control_operation_receipts
        FOR EACH ROW EXECUTE FUNCTION reject_control_receipt_change()
    """)
    op.create_index("ix_control_receipt_history", "control_operation_receipts", ["workspace_id", "created_at"])
    op.create_table(
        "control_test_workspaces",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("confirmed_by", sa.String(120), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "control_test_vehicles",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("vehicle_id", sa.String(36), primary_key=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    for table in ("control_test_vehicles", "control_test_workspaces", "control_operation_receipts", "control_request_nonces"):
        op.drop_table(table)
    op.execute("DROP FUNCTION reject_control_receipt_change()")
