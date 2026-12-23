"""Явная публичность архивной карточки и неизменяемые предыдущие сканы."""
from alembic import op
import sqlalchemy as sa

revision = "a0703_archive_public_history"
down_revision = "a0702_archive_classification"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("archive_classifications", sa.Column("is_public", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("archive_pages", sa.Column("revision", sa.Integer(), server_default="1", nullable=False))
    op.create_check_constraint("ck_archive_pages_revision", "archive_pages", "revision > 0")
    op.create_table(
        "archive_page_revisions",
        sa.Column("page_id", sa.Integer(), sa.ForeignKey("archive_pages.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("media_type", sa.String(24), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("scan_data", sa.LargeBinary(), nullable=False),
        sa.Column("was_public", sa.Boolean(), nullable=False),
        sa.Column("replaced_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_archive_page_revisions_revision"),
        sa.CheckConstraint("byte_size > 0 AND byte_size <= 6291456", name="ck_archive_page_revisions_size"),
        sa.CheckConstraint("length(scan_data) = byte_size AND length(sha256) = 64", name="ck_archive_page_revisions_integrity"),
        sa.CheckConstraint("width > 0 AND height > 0 AND width * height <= 20000000", name="ck_archive_page_revisions_dimensions"),
        sa.CheckConstraint("media_type IN ('image/jpeg','image/png','image/webp')", name="ck_archive_page_revisions_media_type"),
    )


def downgrade():
    db = op.get_bind()
    if (db.scalar(sa.text("SELECT count(*) FROM archive_page_revisions")) or
            db.scalar(sa.text("SELECT count(*) FROM archive_classifications WHERE is_public"))):
        raise RuntimeError("Нельзя удалить историю или действующее разрешение архива; восстановите согласованную копию")
    op.drop_table("archive_page_revisions")
    op.drop_constraint("ck_archive_pages_revision", "archive_pages", type_="check")
    op.drop_column("archive_pages", "revision")
    op.drop_column("archive_classifications", "is_public")
