"""Shared market evidence of source catalogues (Data Studio Stage 2). Global: no account column, no personal data."""

from alembic import op
import sqlalchemy as sa

revision = "d20261206001"
down_revision = "d20261205001"


def upgrade():
    op.create_table(
        "market_evidence_batches",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("catalogue", sa.String(120), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("manufacturer", sa.String(60), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("model_key", sa.String(80), nullable=False),
        sa.Column("generation", sa.String(40), nullable=False, server_default=""),
        sa.Column("year_from", sa.Integer(), nullable=True),
        sa.Column("year_to", sa.Integer(), nullable=True),
        sa.Column("collection", sa.String(20), nullable=False, server_default=""),
        sa.Column("parts", sa.Integer(), nullable=False),
        sa.Column("received", sa.JSON(), nullable=False),
        sa.Column("offers", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(20), nullable=False, server_default="receiving"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("state IN ('receiving','applied','replaced')", name="ck_market_evidence_batch_state"),
    )
    op.create_index("ix_market_evidence_batches_catalogue", "market_evidence_batches", ["catalogue", "received_at"])
    op.create_table(
        "market_evidence_offers",
        sa.Column("source", sa.String(40), primary_key=True),
        sa.Column("catalogue", sa.String(120), primary_key=True),
        sa.Column("article", sa.String(40), primary_key=True),
        sa.Column("manufacturer", sa.String(60), nullable=False),
        sa.Column("model_key", sa.String(80), nullable=False),
        sa.Column("year_from", sa.Integer(), nullable=True),
        sa.Column("year_to", sa.Integer(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("oem", sa.String(80), nullable=False, server_default=""),
        sa.Column("condition", sa.String(60), nullable=False, server_default=""),
        sa.Column("price_uah", sa.Numeric(14, 2), nullable=True),
        sa.Column("observed_at", sa.String(40), nullable=False, server_default=""),
        sa.Column("paths", sa.JSON(), nullable=False),
        sa.Column("batch", sa.String(64), nullable=False),
    )
    op.create_index("ix_market_evidence_offers_model", "market_evidence_offers", ["manufacturer", "model_key"])
    op.create_table(
        "market_evidence_cursor",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("report", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("market_evidence_cursor")
    op.drop_index("ix_market_evidence_offers_model", table_name="market_evidence_offers")
    op.drop_table("market_evidence_offers")
    op.drop_index("ix_market_evidence_batches_catalogue", table_name="market_evidence_batches")
    op.drop_table("market_evidence_batches")
