"""Электронный архив: страницы существующих источников, безопасные сканы."""
from alembic import op
import sqlalchemy as sa

revision = "a0701_archive_pages"
down_revision = "c01_u013_merge"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "archive_pages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("locator", sa.String(96), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("media_type", sa.String(24), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("scan_data", sa.LargeBinary(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("source_id", "locator", name="uq_archive_pages_source_locator"),
        sa.UniqueConstraint("source_id", "position", name="uq_archive_pages_source_position"),
        sa.CheckConstraint("position > 0", name="ck_archive_pages_position"),
        sa.CheckConstraint("length(locator) > 0", name="ck_archive_pages_locator"),
        sa.CheckConstraint("byte_size > 0 AND byte_size <= 6291456", name="ck_archive_pages_size"),
        sa.CheckConstraint("length(scan_data) = byte_size AND length(sha256) = 64",
                           name="ck_archive_pages_integrity_metadata"),
        sa.CheckConstraint("width > 0 AND height > 0 AND width * height <= 20000000",
                           name="ck_archive_pages_dimensions"),
        sa.CheckConstraint("media_type IN ('image/jpeg','image/png','image/webp')",
                           name="ck_archive_pages_media_type"),
    )
    op.create_index("ix_archive_pages_source_public_position", "archive_pages",
                    ["source_id", "is_public", "position"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM archive_pages")):
        raise RuntimeError("Нельзя удалить сканы архива: восстановите согласованную резервную копию")
    op.drop_table("archive_pages")
