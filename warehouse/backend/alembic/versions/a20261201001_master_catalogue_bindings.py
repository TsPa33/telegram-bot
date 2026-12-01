"""Store Master Catalogue bindings without rewriting canonical type history."""
from alembic import op
import sqlalchemy as sa

revision = "a20261201001"
down_revision = "a20261127001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "master_catalogue_bindings",
        sa.Column("type_id", sa.String(36), sa.ForeignKey("canonical_types.id"), primary_key=True),
        sa.Column("master_id", sa.String(36), nullable=False, unique=True),
        sa.Column("manifest_sha", sa.String(64), nullable=False),
        sa.Column("prd", sa.JSON(), nullable=False),
    )
    op.execute(
        "CREATE TRIGGER immutable_master_catalogue_bindings BEFORE UPDATE OR DELETE "
        "ON master_catalogue_bindings FOR EACH ROW EXECUTE FUNCTION canonical_reject_history_change()"
    )


def downgrade():
    op.drop_table("master_catalogue_bindings")
