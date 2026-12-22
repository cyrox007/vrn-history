"""Добавить исторические утверждения, доказательства и историю оценки."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint, false, func, text)

revision = "f2a02b1c69de"
down_revision = "72ab4d6e8f91"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("historical_assertion_groups",
        Column("id", Integer, primary_key=True),
        Column("entity_id", Integer, ForeignKey("historical_entities.id", ondelete="RESTRICT"), nullable=False),
        Column("assertion_type", String(40), nullable=False),
        Column("fact_key", String(120), nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        UniqueConstraint("entity_id","assertion_type","fact_key",name="uq_assertion_group_fact"),
    )
    op.create_index("ix_assertion_groups_entity","historical_assertion_groups",["entity_id","assertion_type","id"])
    op.create_table("historical_assertions",
        Column("id", Integer, primary_key=True),
        Column("group_id", Integer, ForeignKey("historical_assertion_groups.id", ondelete="CASCADE"), nullable=False),
        Column("value_kind", String(16), nullable=False),
        Column("value_text", Text),
        Column("value_entity_id", Integer, ForeignKey("historical_entities.id", ondelete="SET NULL")),
        Column("event_id", Integer, ForeignKey("historical_events.id", ondelete="SET NULL")),
        Column("relation_id", Integer, ForeignKey("historical_relations.id", ondelete="SET NULL")),
        Column("date_qualifier", String(16)),
        Column("start_year", Integer),
        Column("start_month", Integer),
        Column("start_day", Integer),
        Column("end_year", Integer),
        Column("end_month", Integer),
        Column("end_day", Integer),
        Column("date_original", String(255)),
        Column("calendar_style", String(16)),
        Column("status", String(16), nullable=False, server_default="unreviewed"),
        Column("is_public", Boolean, nullable=False, server_default=false()),
        Column("is_primary", Boolean, nullable=False, server_default=false()),
        Column("origin_article_id", Integer, ForeignKey("articles.id", ondelete="SET NULL")),
        Column("provenance", Text),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        UniqueConstraint("group_id","id",name="uq_assertion_group_id"),
        CheckConstraint("status IN ('unreviewed','tentative','confirmed','disputed','refuted')",name="ck_assertion_status"),
        CheckConstraint("value_kind IN ('text','date','entity','event','relation')",name="ck_assertion_value_kind"),
        CheckConstraint("(value_kind = 'date' AND date_qualifier IS NOT NULL AND value_text IS NULL AND value_entity_id IS NULL AND event_id IS NULL AND relation_id IS NULL) OR (value_kind <> 'date' AND date_qualifier IS NULL AND start_year IS NULL AND start_month IS NULL AND start_day IS NULL AND end_year IS NULL AND end_month IS NULL AND end_day IS NULL AND date_original IS NULL AND calendar_style IS NULL AND value_text IS NOT NULL)",name="ck_assertion_value_shape"),
        CheckConstraint("(value_entity_id IS NULL OR value_kind = 'entity') AND (event_id IS NULL OR value_kind = 'event') AND (relation_id IS NULL OR value_kind = 'relation')",name="ck_assertion_reference_shape"),
        CheckConstraint("date_qualifier IS NULL OR date_qualifier IN ('exact','circa','before','after','between','unknown')",name="ck_assertion_date_qualifier"),
        CheckConstraint("calendar_style IS NULL OR calendar_style IN ('julian','gregorian','unknown')",name="ck_assertion_calendar"),
        CheckConstraint("(start_month IS NULL OR (start_year IS NOT NULL AND start_month BETWEEN 1 AND 12)) AND (start_day IS NULL OR (start_month IS NOT NULL AND start_day BETWEEN 1 AND 31)) AND (end_month IS NULL OR (end_year IS NOT NULL AND end_month BETWEEN 1 AND 12)) AND (end_day IS NULL OR (end_month IS NOT NULL AND end_day BETWEEN 1 AND 31))",name="ck_assertion_date_parts"),
        CheckConstraint("date_qualifier IS NULL OR ((date_qualifier = 'unknown' AND start_year IS NULL AND end_year IS NULL) OR (date_qualifier = 'between' AND start_year IS NOT NULL AND end_year IS NOT NULL) OR (date_qualifier IN ('exact','circa','before','after') AND start_year IS NOT NULL AND end_year IS NULL))",name="ck_assertion_date_range"),
        CheckConstraint("end_year IS NULL OR start_year < end_year OR (start_year = end_year AND (coalesce(start_month,1) < coalesce(end_month,12) OR (coalesce(start_month,1) = coalesce(end_month,12) AND coalesce(start_day,1) <= coalesce(end_day,31))))",name="ck_assertion_date_order"),
    )
    op.create_index("ix_assertions_group","historical_assertions",["group_id","id"])
    op.create_index("uq_assertions_primary","historical_assertions",["group_id"],unique=True,postgresql_where=text("is_primary"),sqlite_where=text("is_primary"))
    op.create_table("historical_assertion_evidence",
        Column("id", Integer, primary_key=True),
        Column("assertion_id", Integer, ForeignKey("historical_assertions.id", ondelete="CASCADE"), nullable=False),
        Column("source_id", Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False),
        Column("article_citation_id", Integer, ForeignKey("article_citations.id", ondelete="SET NULL")),
        Column("event_citation_id", Integer, ForeignKey("event_citations.id", ondelete="SET NULL")),
        Column("character", String(16), nullable=False),
        Column("locator", String(160)),
        Column("archive_code", String(160)),
        Column("quote", Text),
        Column("note", Text),
        Column("provenance", Text),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        CheckConstraint("character IN ('supports','refutes','indirect','context')",name="ck_assertion_evidence_character"),
        CheckConstraint("article_citation_id IS NULL OR event_citation_id IS NULL",name="ck_assertion_evidence_one_citation"),
    )
    op.create_index("ix_assertion_evidence_assertion","historical_assertion_evidence",["assertion_id","id"])
    op.create_index("ix_assertion_evidence_source","historical_assertion_evidence",["source_id","assertion_id"])
    op.create_table("historical_assertion_decisions",
        Column("id", Integer, primary_key=True),
        Column("assertion_id", Integer, ForeignKey("historical_assertions.id", ondelete="CASCADE"), nullable=False),
        Column("editor_id", Integer, ForeignKey("users.id", ondelete="SET NULL")),
        Column("editor_name", String(80), nullable=False),
        Column("previous_status", String(16), nullable=False),
        Column("new_status", String(16), nullable=False),
        Column("previous_primary", Boolean, nullable=False),
        Column("new_primary", Boolean, nullable=False),
        Column("previous_public", Boolean, nullable=False),
        Column("new_public", Boolean, nullable=False),
        Column("argument", Text, nullable=False),
        Column("revision_reason", Text),
        Column("evidence_snapshot", JSON, nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),

    )
    op.create_index("ix_assertion_decisions_assertion","historical_assertion_decisions",["assertion_id","id"])
    op.create_table("historical_assertion_links",
        Column("id", Integer, primary_key=True),
        Column("group_id", Integer, nullable=False),
        Column("left_id", Integer, nullable=False),
        Column("right_id", Integer, nullable=False),
        Column("kind", String(20), nullable=False),
        Column("note", Text),
        ForeignKeyConstraint(["group_id","left_id"],["historical_assertions.group_id","historical_assertions.id"],ondelete="CASCADE",name="fk_assertion_link_left_group"),
        ForeignKeyConstraint(["group_id","right_id"],["historical_assertions.group_id","historical_assertions.id"],ondelete="CASCADE",name="fk_assertion_link_right_group"),
        CheckConstraint("left_id < right_id",name="ck_assertion_link_order"),
        CheckConstraint("kind IN ('alternative','contradiction','variant','compatible')",name="ck_assertion_link_kind"),
        UniqueConstraint("left_id","right_id",name="uq_assertion_link_pair"),
    )
    op.create_index("ix_assertion_links_right","historical_assertion_links",["right_id","left_id"])
    for name, table in (("source_id","research_sources"),("article_citation_id","article_citations"),("event_citation_id","event_citations")):
        op.add_column("historical_relation_evidence", Column(name, Integer))
        op.create_foreign_key("fk_relation_evidence_" + name,"historical_relation_evidence",table,[name],["id"], ondelete="SET NULL")
    op.create_check_constraint("ck_relation_evidence_one_citation","historical_relation_evidence","article_citation_id IS NULL OR event_citation_id IS NULL")
    op.drop_constraint("ck_research_suggestions_type","research_suggestions",type_="check")
    op.drop_constraint("ck_research_suggestions_status","research_suggestions",type_="check")
    op.create_check_constraint("ck_research_suggestions_type","research_suggestions","suggestion_type IN ('profile','event','relation','citation','assertion')")
    op.create_check_constraint("ck_research_suggestions_status","research_suggestions","status IN ('pending','accepted','rejected','stale','deferred')")
    op.add_column("research_suggestions",Column("assertion_group_id",Integer))
    op.create_foreign_key("fk_suggestion_assertion_group","research_suggestions","historical_assertion_groups",["assertion_group_id"],["id"], ondelete="RESTRICT")
    op.create_check_constraint("ck_research_suggestions_assertion_group","research_suggestions","(suggestion_type = 'assertion' AND assertion_group_id IS NOT NULL) OR (suggestion_type <> 'assertion' AND assertion_group_id IS NULL)")
    op.add_column("research_suggestions",Column("version",Integer,nullable=False,server_default="1"))
    op.add_column("research_suggestions",Column("basis_hash",String(64)))
    op.add_column("research_suggestions",Column("decision_history",JSON))
    op.create_index("ix_research_suggestions_queue","research_suggestions",["status","suggestion_type","article_id","id"])


def downgrade():
    # Откат схемы после ручной проверки требует восстановления согласованной копии.
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM research_suggestions WHERE suggestion_type = 'assertion' OR status = 'deferred' OR decision_history IS NOT NULL")):
        raise RuntimeError("Нельзя потерять историю вопросов: восстановите согласованную резервную копию")
    for table in ("historical_assertion_groups","historical_assertions","historical_assertion_evidence",
                  "historical_assertion_links","historical_assertion_decisions"):
        if op.get_bind().scalar(sa.text(f"SELECT count(*) FROM {table}")):
            raise RuntimeError("Нельзя удалить исторические данные; восстановите согласованную резервную копию")
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM historical_relation_evidence WHERE source_id IS NOT NULL OR article_citation_id IS NOT NULL OR event_citation_id IS NOT NULL")):
        raise RuntimeError("Нельзя удалить явные привязки исторических доказательств")
    op.drop_index("ix_research_suggestions_queue",table_name="research_suggestions")
    op.drop_constraint("ck_research_suggestions_assertion_group","research_suggestions",type_="check")
    op.drop_constraint("fk_suggestion_assertion_group","research_suggestions",type_="foreignkey")
    for name in ("assertion_group_id","version","basis_hash","decision_history"):
        op.drop_column("research_suggestions",name)
    op.drop_constraint("ck_research_suggestions_type","research_suggestions",type_="check")
    op.drop_constraint("ck_research_suggestions_status","research_suggestions",type_="check")
    op.create_check_constraint("ck_research_suggestions_type","research_suggestions","suggestion_type IN ('profile','event','relation','citation')")
    op.create_check_constraint("ck_research_suggestions_status","research_suggestions","status IN ('pending','accepted','rejected','stale')")
    op.drop_constraint("ck_relation_evidence_one_citation","historical_relation_evidence",type_="check")
    for name in ("event_citation_id","article_citation_id","source_id"):
        op.drop_constraint("fk_relation_evidence_" + name,"historical_relation_evidence",type_="foreignkey")
        op.drop_column("historical_relation_evidence",name)
    op.drop_table("historical_assertion_links")
    op.drop_table("historical_assertion_decisions")
    op.drop_table("historical_assertion_evidence")
    op.drop_table("historical_assertions")
    op.drop_table("historical_assertion_groups")
