"""Add transactional cache generations and indexes for public/admin reads.

Revision ID: 7d14c9a2b860
Revises: e1dc761ff3df
"""
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision = "7d14c9a2b860"
down_revision = "e1dc761ff3df"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_articles_status_created_id", "articles", ["status", "created_at", "id"]),
    ("ix_articles_status_title_id", "articles", ["status", "title", "id"]),
    ("ix_articles_category_status_id", "articles", ["category_id", "status", "id"]),
    ("ix_articles_category_status_updated", "articles", ["category_id", "status", "updated_at", "created_at", "id"]),
    ("ix_articles_category_title_id", "articles", ["category_id", "title", "id"]),
    ("ix_articles_author_id", "articles", ["author_id"]),
    ("ix_categories_parent_name_id", "categories", ["parent_id", "name", "id"]),
    ("ix_tags_name_lower", "tags", [sa.text("lower(name)")]),
    ("ix_article_tags_article_tag", "article_tags", ["article_id", "tag_id"]),
    ("ix_article_tags_tag_id", "article_tags", ["tag_id"]),
    ("ix_article_views_viewed_at", "article_views", ["viewed_at"]),
)


def upgrade():
    versions = op.create_table(
        "content_cache_versions",
        sa.Column("scope", sa.String(32), primary_key=True),
        sa.Column("token", sa.String(32), nullable=False),
    )
    op.bulk_insert(versions, [{"scope": "public", "token": uuid4().hex}])
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns)


def downgrade():
    for name, table, columns in reversed(INDEXES):
        op.drop_index(name, table_name=table)
    op.drop_table("content_cache_versions")
