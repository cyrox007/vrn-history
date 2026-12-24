"""Классификация существующих архивных источников."""
import sqlalchemy as sa
from alembic import op

revision = "a0702_archive_classification"
down_revision = "a0701_archive_pages"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "archive_classifications",
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("research_sources.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("repository", sa.String(120), nullable=True),
        sa.Column("fund", sa.String(80), nullable=True),
        sa.Column("inventory", sa.String(80), nullable=True),
        sa.Column("file_number", sa.String(80), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("kind IN ('vev', 'metric', 'clergy', 'confession', 'decree', 'photo', 'map', 'other')",
                           name="ck_archive_classifications_kind"),
        sa.CheckConstraint("version > 0", name="ck_archive_classifications_version"),
    )
    op.create_index("ix_archive_classifications_kind_source", "archive_classifications", ["kind", "source_id"])
    op.create_index("ix_archive_classifications_hierarchy", "archive_classifications",
                    ["repository", "fund", "inventory", "file_number"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM archive_classifications")):
        raise RuntimeError("Нельзя удалить классификацию архива: восстановите согласованную резервную копию")
    op.drop_table("archive_classifications")
