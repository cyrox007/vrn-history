"""A17 moderated comments, default private."""
from alembic import op
import sqlalchemy as sa
revision="a17_discussion"
down_revision="a16_telegram_channel"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table("article_comments",
        sa.Column("id",sa.Integer(),primary_key=True),
        sa.Column("article_id",sa.Integer(),sa.ForeignKey("articles.id",ondelete="CASCADE"),nullable=False),
        sa.Column("owner_id",sa.Integer(),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),
        sa.Column("binding",sa.String(64),nullable=False),sa.Column("fingerprint",sa.String(64),nullable=False),
        sa.Column("display_name",sa.String(60),nullable=False),sa.Column("body",sa.Text(),nullable=False),
        sa.Column("status",sa.String(12),nullable=False,server_default="pending"),
        sa.Column("version",sa.Integer(),nullable=False,server_default="1"),
        sa.Column("created_at",sa.DateTime(),nullable=False),
        sa.Column("reviewed_by",sa.Integer(),sa.ForeignKey("users.id",ondelete="SET NULL")),
        sa.Column("reviewed_at",sa.DateTime()),
        sa.CheckConstraint("status IN ('pending','approved','rejected','withdrawn')",name="ck_article_comment_status"),
        sa.UniqueConstraint("owner_id","article_id","fingerprint",name="uq_article_comment_submission"))
    op.create_index("ix_article_comments_public","article_comments",["article_id","binding","status","id"])
    op.create_index("ix_article_comments_owner","article_comments",["owner_id","created_at","id"])
    op.create_index("ix_article_comments_moderation","article_comments",["status","id"])

def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM article_comments LIMIT 1")).first():
        raise RuntimeError("Откат удалит историю комментариев и решений модерации.")
    op.drop_table("article_comments")
