"""Remember source origin to avoid implicit visibility after backfill rollback."""

from alembic import op
import sqlalchemy as sa


revision = "72ab4d6e8f91"
down_revision = "f90c8c0b27a4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "research_sources",
        sa.Column("legacy_backfill_only", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("research_sources", "legacy_backfill_only")
