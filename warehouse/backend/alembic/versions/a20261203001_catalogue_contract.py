"""Store versioned Data Engine publications and retain receipt provenance."""
from alembic import op
import sqlalchemy as sa

revision = "a20261203001"
down_revision = "a20261201001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "catalogue_contract_snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("source_sha", sa.String(64)),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "scope", "content_sha", name="uq_contract_snapshot_content"),
    )
    op.create_table(
        "catalogue_contract_heads",
        sa.Column("account_id", sa.String(36), primary_key=True),
        sa.Column("scope", sa.String(64), primary_key=True),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id", "scope", "content_sha"],
            ["catalogue_contract_snapshots.account_id", "catalogue_contract_snapshots.scope",
             "catalogue_contract_snapshots.content_sha"],
            name="fk_contract_head_snapshot",
        ),
    )
    op.add_column("parts", sa.Column("catalogue_origin", sa.JSON()))
    op.alter_column("dismantling_items", "quantity", existing_type=sa.Integer(), nullable=True)


def downgrade():
    connection = op.get_bind()
    bound = connection.execute(sa.text("SELECT 1 FROM catalogue_contract_snapshots LIMIT 1")).scalar()
    if bound:
        raise RuntimeError("Catalogue history exists; roll back the active snapshot and application instead")
    op.alter_column("dismantling_items", "quantity", existing_type=sa.Integer(), nullable=False)
    op.drop_column("parts", "catalogue_origin")
    op.drop_table("catalogue_contract_heads")
    op.drop_table("catalogue_contract_snapshots")
