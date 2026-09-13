"""Add article passports, archival sources and typed relations.

Revision ID: f4b9c2d7a103
Revises: 7d14c9a2b860
"""
from alembic import op
import sqlalchemy as sa


revision = "f4b9c2d7a103"
down_revision = "7d14c9a2b860"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "article_profiles",
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False, server_default="article"),
        sa.Column("alternate_names", sa.Text(), nullable=True),
        sa.Column("birth_date", sa.Date(), nullable=True),
        sa.Column("death_date", sa.Date(), nullable=True),
        sa.Column("church_rank", sa.String(length=120), nullable=True),
        sa.Column("secular_name", sa.String(length=255), nullable=True),
        sa.Column("location", sa.String(length=255), nullable=True),
        sa.Column("founded_year", sa.Integer(), nullable=True),
        sa.Column("closed_year", sa.Integer(), nullable=True),
        sa.Column("current_state", sa.String(length=120), nullable=True),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("article_id"),
    )
    op.create_table(
        "article_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("publication", sa.String(length=255), nullable=True),
        sa.Column("publication_year", sa.Integer(), nullable=True),
        sa.Column("issue", sa.String(length=80), nullable=True),
        sa.Column("pages", sa.String(length=80), nullable=True),
        sa.Column("archive_code", sa.String(length=160), nullable=True),
        sa.Column("url", sa.String(length=500), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_article_sources_article_position",
        "article_sources", ["article_id", "position", "id"],
    )
    op.create_table(
        "article_relations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("related_article_id", sa.Integer(), nullable=False),
        sa.Column("relation_type", sa.String(length=40), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["related_article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "article_id", "related_article_id", "relation_type",
            name="uq_article_relations_direction_type",
        ),
    )
    op.create_index(
        "ix_article_relations_related",
        "article_relations", ["related_article_id", "relation_type"],
    )


def downgrade():
    op.drop_index("ix_article_relations_related", table_name="article_relations")
    op.drop_table("article_relations")
    op.drop_index(
        "ix_article_sources_article_position", table_name="article_sources"
    )
    op.drop_table("article_sources")
    op.drop_table("article_profiles")
