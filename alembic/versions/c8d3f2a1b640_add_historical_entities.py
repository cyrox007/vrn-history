"""Add stable historical entity identities and link article passports.

Revision ID: c8d3f2a1b640
Revises: b7c2e91d4f30
"""
from alembic import op
import sqlalchemy as sa


revision = "c8d3f2a1b640"
down_revision = "b7c2e91d4f30"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "historical_entities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("canonical_name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("primary_article_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "kind IN ('person', 'church', 'place')",
            name="ck_historical_entities_kind",
        ),
        sa.ForeignKeyConstraint(
            ["primary_article_id"], ["articles.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_historical_entities_slug"),
        sa.UniqueConstraint(
            "primary_article_id", "kind",
            name="uq_historical_entities_primary_article_kind",
        ),
    )
    op.create_index(
        "ix_historical_entities_kind_name",
        "historical_entities", ["kind", "canonical_name", "id"],
    )
    op.create_index(
        "ix_historical_entities_primary_article",
        "historical_entities", ["primary_article_id", "id"],
    )

    with op.batch_alter_table("article_profiles") as batch:
        batch.add_column(sa.Column("entity_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_article_profiles_entity_id_historical_entities",
            "historical_entities",
            ["entity_id"], ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_article_profiles_entity_id", ["entity_id"])

    # Soft migration: every existing person/temple passport receives a stable
    # identity, while all legacy passport fields stay untouched. Article slugs
    # are globally unique already, so they are safe initial entity slugs.
    op.execute(sa.text("""
        INSERT INTO historical_entities (
            kind, canonical_name, slug, primary_article_id, created_at, updated_at
        )
        SELECT
            CASE WHEN p.kind = 'person' THEN 'person' ELSE 'church' END,
            a.title,
            a.slug,
            a.id,
            COALESCE(a.created_at, CURRENT_TIMESTAMP),
            COALESCE(a.updated_at, a.created_at, CURRENT_TIMESTAMP)
        FROM article_profiles AS p
        JOIN articles AS a ON a.id = p.article_id
        WHERE p.kind IN ('person', 'temple')
    """))

    op.execute(sa.text("""
        UPDATE article_profiles
        SET entity_id = (
            SELECT e.id
            FROM historical_entities AS e
            WHERE e.primary_article_id = article_profiles.article_id
            ORDER BY e.id
            LIMIT 1
        )
        WHERE kind IN ('person', 'temple')
    """))


def downgrade():
    with op.batch_alter_table("article_profiles") as batch:
        batch.drop_index("ix_article_profiles_entity_id")
        batch.drop_constraint(
            "fk_article_profiles_entity_id_historical_entities",
            type_="foreignkey",
        )
        batch.drop_column("entity_id")

    op.drop_index(
        "ix_historical_entities_primary_article", table_name="historical_entities"
    )
    op.drop_index(
        "ix_historical_entities_kind_name", table_name="historical_entities"
    )
    op.drop_table("historical_entities")
