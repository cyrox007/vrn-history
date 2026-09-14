from alembic import op
import sqlalchemy as sa

revision = "b7c2e91d4f30"
down_revision = "a6f4c8d9e210"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "article_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(length=80), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("article_version", sa.String(length=80), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_article_revisions_article_id", "article_revisions", ["article_id"])
    op.create_index("ix_article_revisions_article_created", "article_revisions", ["article_id", "created_at", "id"])
    op.create_index("ix_article_revisions_user_created", "article_revisions", ["user_id", "created_at", "id"])


def downgrade():
    op.drop_index("ix_article_revisions_user_created", table_name="article_revisions")
    op.drop_index("ix_article_revisions_article_created", table_name="article_revisions")
    op.drop_index("ix_article_revisions_article_id", table_name="article_revisions")
    op.drop_table("article_revisions")
