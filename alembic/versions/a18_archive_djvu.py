"""Приватный DjVu оригинал и связь с точной выбранной страницей."""
from alembic import op
import sqlalchemy as sa

revision = "a18_archive_djvu"
down_revision = "a17_discussion"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("archive_djvu_documents",
                    sa.Column("sha256", sa.String(64), primary_key=True),
                    sa.Column("byte_size", sa.Integer(), nullable=False),
                    sa.Column("page_count", sa.Integer(), nullable=False),
                    sa.Column("data", sa.LargeBinary(), nullable=False),
                    sa.CheckConstraint("length(sha256) = 64 AND byte_size > 0 AND byte_size <= 6291456 AND length(data) = byte_size", name="ck_archive_djvu_integrity"),
                    sa.CheckConstraint("page_count BETWEEN 1 AND 100", name="ck_archive_djvu_count"))
    for table in ("archive_pages", "archive_page_revisions"):
        op.add_column(table, sa.Column("djvu_sha256", sa.String(64), nullable=True))
        op.add_column(table, sa.Column("djvu_page", sa.Integer(), nullable=True))
        op.create_foreign_key(f"fk_{table}_djvu", table, "archive_djvu_documents", ["djvu_sha256"], ["sha256"], ondelete="RESTRICT")
        op.create_check_constraint(f"ck_{table}_djvu", table, "(djvu_sha256 IS NULL AND djvu_page IS NULL) OR (djvu_sha256 IS NOT NULL AND djvu_page IS NOT NULL AND djvu_page BETWEEN 1 AND 100)")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM archive_djvu_documents")):
        raise RuntimeError("Нельзя удалить сохранённые оригиналы DjVu; восстановите согласованную копию")
    for table in ("archive_page_revisions", "archive_pages"):
        op.drop_constraint(f"ck_{table}_djvu", table, type_="check")
        op.drop_constraint(f"fk_{table}_djvu", table, type_="foreignkey")
        op.drop_column(table, "djvu_page")
        op.drop_column(table, "djvu_sha256")
    op.drop_table("archive_djvu_documents")
