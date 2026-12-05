"""Shared price references found on demand and the budget of paid lookups (Data Studio 1.0)."""

from alembic import op
import sqlalchemy as sa

revision = "d20261205001"
down_revision = "c20261204001"


def upgrade():
    op.create_table(
        "shared_price_references",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("question", sa.JSON(), nullable=False),
        sa.Column("answer", sa.JSON(), nullable=True),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("error", sa.String(60), nullable=False, server_default=""),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("kind", "fingerprint", name="uq_shared_price_question"),
        sa.CheckConstraint("kind IN ('used','new')", name="ck_shared_price_kind"),
        sa.CheckConstraint("state IN ('searching','found','not_enough','unavailable')", name="ck_shared_price_state"),
    )
    op.create_index("ix_shared_price_pending", "shared_price_references", ["state", "asked_at"])
    op.create_table(
        "price_lookup_spend",
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("provider", sa.String(20), primary_key=True),
        sa.Column("requester", sa.String(64), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("count >= 0", name="ck_price_lookup_spend_count"),
    )


def downgrade():
    op.drop_table("price_lookup_spend")
    op.drop_index("ix_shared_price_pending", table_name="shared_price_references")
    op.drop_table("shared_price_references")
