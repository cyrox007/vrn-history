"""Add historical events and reviewable research suggestions.

Revision ID: e4f1a2b7c930
Revises: d9e4b7c2a510
"""
from alembic import op
import sqlalchemy as sa


revision = "e4f1a2b7c930"
down_revision = "d9e4b7c2a510"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "historical_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("date_qualifier", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("start_year", sa.Integer(), nullable=True),
        sa.Column("start_month", sa.Integer(), nullable=True),
        sa.Column("start_day", sa.Integer(), nullable=True),
        sa.Column("end_year", sa.Integer(), nullable=True),
        sa.Column("end_month", sa.Integer(), nullable=True),
        sa.Column("end_day", sa.Integer(), nullable=True),
        sa.Column("place_text", sa.String(length=255), nullable=True),
        sa.Column("place_entity_id", sa.Integer(), sa.ForeignKey("historical_entities.id", ondelete="SET NULL"), nullable=True),
        sa.Column("origin_article_id", sa.Integer(), sa.ForeignKey("articles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('birth','death','ordination','appointment','service','founded','consecrated','closed','destroyed','restored','other')",
            name="ck_historical_events_type",
        ),
        sa.CheckConstraint(
            "date_qualifier IN ('exact','circa','before','after','between','unknown')",
            name="ck_historical_events_date_qualifier",
        ),
        sa.CheckConstraint("start_month IS NULL OR (start_month >= 1 AND start_month <= 12)", name="ck_historical_events_start_month"),
        sa.CheckConstraint("end_month IS NULL OR (end_month >= 1 AND end_month <= 12)", name="ck_historical_events_end_month"),
        sa.CheckConstraint("start_day IS NULL OR (start_day >= 1 AND start_day <= 31)", name="ck_historical_events_start_day"),
        sa.CheckConstraint("end_day IS NULL OR (end_day >= 1 AND end_day <= 31)", name="ck_historical_events_end_day"),
    )
    op.create_index("ix_historical_events_type_date", "historical_events", ["event_type", "start_year", "start_month", "start_day", "id"])
    op.create_index("ix_historical_events_origin_article", "historical_events", ["origin_article_id", "id"])
    op.create_index("ix_historical_events_place_entity", "historical_events", ["place_entity_id", "id"])

    op.create_table(
        "historical_event_participants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("historical_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_id", sa.Integer(), sa.ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=False, server_default="subject"),
        sa.UniqueConstraint("event_id", "entity_id", "role", name="uq_historical_event_participant"),
    )
    op.create_index("ix_historical_event_participants_entity", "historical_event_participants", ["entity_id", "event_id", "id"])

    op.create_table(
        "event_citations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("historical_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("pages", sa.String(length=80), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_event_citations_event_position", "event_citations", ["event_id", "position", "id"])
    op.create_index("ix_event_citations_source", "event_citations", ["source_id", "event_id", "id"])

    op.create_table(
        "research_suggestions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("article_id", sa.Integer(), sa.ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("suggestion_type", sa.String(length=16), nullable=False),
        sa.Column("target_key", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("evidence_text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("extractor_version", sa.String(length=32), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.CheckConstraint("suggestion_type IN ('profile','event')", name="ck_research_suggestions_type"),
        sa.CheckConstraint("status IN ('pending','accepted','rejected','stale')", name="ck_research_suggestions_status"),
        sa.UniqueConstraint("article_id", "fingerprint", name="uq_research_suggestions_article_fingerprint"),
    )
    op.create_index("ix_research_suggestions_article_status", "research_suggestions", ["article_id", "status", "id"])
    op.create_index("ix_research_suggestions_status_confidence", "research_suggestions", ["status", "confidence", "id"])


def downgrade():
    op.drop_index("ix_research_suggestions_status_confidence", table_name="research_suggestions")
    op.drop_index("ix_research_suggestions_article_status", table_name="research_suggestions")
    op.drop_table("research_suggestions")
    op.drop_index("ix_event_citations_source", table_name="event_citations")
    op.drop_index("ix_event_citations_event_position", table_name="event_citations")
    op.drop_table("event_citations")
    op.drop_index("ix_historical_event_participants_entity", table_name="historical_event_participants")
    op.drop_table("historical_event_participants")
    op.drop_index("ix_historical_events_place_entity", table_name="historical_events")
    op.drop_index("ix_historical_events_origin_article", table_name="historical_events")
    op.drop_index("ix_historical_events_type_date", table_name="historical_events")
    op.drop_table("historical_events")
