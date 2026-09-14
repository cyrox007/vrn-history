"""Add canonical historical entity relations.

Revision ID: f5b2c3d4e610
Revises: e4f1a2b7c930
"""
from alembic import op
import sqlalchemy as sa

revision = "f5b2c3d4e610"
down_revision = "e4f1a2b7c930"
branch_labels = None
depends_on = None


def _replace_suggestion_type_constraint(expression):
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("research_suggestions", recreate="always") as batch:
            batch.drop_constraint("ck_research_suggestions_type", type_="check")
            batch.create_check_constraint("ck_research_suggestions_type", expression)
    else:
        op.drop_constraint("ck_research_suggestions_type", "research_suggestions", type_="check")
        op.create_check_constraint("ck_research_suggestions_type", "research_suggestions", expression)


def upgrade():
    _replace_suggestion_type_constraint("suggestion_type IN ('profile','event','relation')")

    op.create_table(
        "historical_relations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_entity_id", sa.Integer(), sa.ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_entity_id", sa.Integer(), sa.ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relation_type", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "source_entity_id", "target_entity_id", "relation_type",
            name="uq_historical_relations_direction_type",
        ),
    )
    op.create_index(
        "ix_historical_relations_source_type",
        "historical_relations",
        ["source_entity_id", "relation_type", "target_entity_id", "id"],
    )
    op.create_index(
        "ix_historical_relations_target_type",
        "historical_relations",
        ["target_entity_id", "relation_type", "source_entity_id", "id"],
    )

    op.create_table(
        "historical_relation_evidence",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("relation_id", sa.Integer(), sa.ForeignKey("historical_relations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("origin_article_id", sa.Integer(), sa.ForeignKey("articles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "relation_id", "origin_article_id",
            name="uq_historical_relation_evidence_article",
        ),
    )
    op.create_index(
        "ix_historical_relation_evidence_article",
        "historical_relation_evidence",
        ["origin_article_id", "relation_id", "id"],
    )


def downgrade():
    op.drop_index("ix_historical_relation_evidence_article", table_name="historical_relation_evidence")
    op.drop_table("historical_relation_evidence")
    op.drop_index("ix_historical_relations_target_type", table_name="historical_relations")
    op.drop_index("ix_historical_relations_source_type", table_name="historical_relations")
    op.drop_table("historical_relations")
    _replace_suggestion_type_constraint("suggestion_type IN ('profile','event')")
