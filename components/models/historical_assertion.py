"""Редакторские утверждения: отдельный слой над историческими объектами и источниками."""
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint, false, func, text)
from sqlalchemy.orm import relationship
from database import Base


class HistoricalAssertionGroup(Base):
    __tablename__ = "historical_assertion_groups"
    __table_args__ = (
        UniqueConstraint("entity_id","assertion_type","fact_key",name="uq_assertion_group_fact"),
        Index("ix_assertion_groups_entity","entity_id","assertion_type","id"),
    )

    id = Column(Integer, primary_key=True)
    entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="RESTRICT"), nullable=False)
    assertion_type = Column(String(40), nullable=False)
    fact_key = Column(String(120), nullable=False)
    editor_version = Column(Integer,nullable=False,default=1,server_default="1")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=func.now())
    entity = relationship("HistoricalEntity")
    assertions = relationship("HistoricalAssertion", back_populates="group", order_by="HistoricalAssertion.id", cascade="all, delete-orphan")

class HistoricalAssertion(Base):
    __tablename__ = "historical_assertions"
    __table_args__ = (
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
        Index("ix_assertions_group","group_id","id"),
        Index("uq_assertions_primary","group_id",unique=True,postgresql_where=text("is_primary"),sqlite_where=text("is_primary")),
    )

    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("historical_assertion_groups.id", ondelete="CASCADE"), nullable=False)
    value_kind = Column(String(16), nullable=False)
    value_text = Column(Text)
    value_entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="SET NULL"))
    event_id = Column(Integer, ForeignKey("historical_events.id", ondelete="SET NULL"))
    relation_id = Column(Integer, ForeignKey("historical_relations.id", ondelete="SET NULL"))
    date_qualifier = Column(String(16))
    start_year = Column(Integer)
    start_month = Column(Integer)
    start_day = Column(Integer)
    end_year = Column(Integer)
    end_month = Column(Integer)
    end_day = Column(Integer)
    date_original = Column(String(255))
    calendar_style = Column(String(16))
    status = Column(String(16), nullable=False, default="unreviewed", server_default="unreviewed")
    is_public = Column(Boolean, nullable=False, default=False, server_default=false())
    is_primary = Column(Boolean, nullable=False, default=False, server_default=false())
    origin_article_id = Column(Integer, ForeignKey("articles.id", ondelete="SET NULL"))
    provenance = Column(Text)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=func.now())
    group = relationship("HistoricalAssertionGroup", back_populates="assertions")
    value_entity = relationship("HistoricalEntity", foreign_keys=[value_entity_id])
    event = relationship("HistoricalEvent")
    relation = relationship("HistoricalRelation")
    origin_article = relationship("Article")
    evidence = relationship("AssertionEvidence", back_populates="assertion", order_by="AssertionEvidence.id", cascade="all, delete-orphan")
    decisions = relationship("AssertionDecision", back_populates="assertion", order_by="AssertionDecision.id", cascade="all, delete-orphan")

def _citation_scope_default(context):
    """Фиксируем способ привязки при создании доказательства, не при чтении."""
    values = context.get_current_parameters()
    if values.get("article_citation_id") is not None:
        return "article"
    if values.get("event_citation_id") is not None:
        return "event"
    return "source"


class AssertionEvidence(Base):
    __tablename__ = "historical_assertion_evidence"
    __table_args__ = (
        CheckConstraint("character IN ('supports','refutes','indirect','context')",name="ck_assertion_evidence_character"),
        CheckConstraint("article_citation_id IS NULL OR event_citation_id IS NULL",name="ck_assertion_evidence_one_citation"),
        CheckConstraint("citation_scope IN ('source','article','event','unknown') AND "
            "(article_citation_id IS NULL OR citation_scope = 'article') AND "
            "(event_citation_id IS NULL OR citation_scope = 'event')",name="ck_assertion_evidence_citation_scope"),
        Index("ix_assertion_evidence_assertion","assertion_id","id"),
        Index("ix_assertion_evidence_source","source_id","assertion_id"),
    )

    id = Column(Integer, primary_key=True)
    assertion_id = Column(Integer, ForeignKey("historical_assertions.id", ondelete="CASCADE"), nullable=False)
    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False)
    article_citation_id = Column(Integer, ForeignKey("article_citations.id", ondelete="SET NULL"))
    event_citation_id = Column(Integer, ForeignKey("event_citations.id", ondelete="SET NULL"))
    citation_scope = Column(String(16), nullable=False, default=_citation_scope_default, server_default="unknown")
    character = Column(String(16), nullable=False)
    locator = Column(String(160))
    archive_code = Column(String(160))
    quote = Column(Text)
    note = Column(Text)
    provenance = Column(Text)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=func.now())
    assertion = relationship("HistoricalAssertion", back_populates="evidence")
    source = relationship("ResearchSource")
    article_citation = relationship("ArticleCitation", primaryjoin="and_(AssertionEvidence.article_citation_id == ArticleCitation.id, AssertionEvidence.source_id == ArticleCitation.source_id)", foreign_keys=[article_citation_id], viewonly=True)
    event_citation = relationship("EventCitation", primaryjoin="and_(AssertionEvidence.event_citation_id == EventCitation.id, AssertionEvidence.source_id == EventCitation.source_id)", foreign_keys=[event_citation_id], viewonly=True)

class AssertionDecision(Base):
    __tablename__ = "historical_assertion_decisions"
    __table_args__ = (
        Index("ix_assertion_decisions_assertion","assertion_id","id"),
    )

    id = Column(Integer, primary_key=True)
    assertion_id = Column(Integer, ForeignKey("historical_assertions.id", ondelete="CASCADE"), nullable=False)
    editor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    editor_name = Column(String(80), nullable=False)
    previous_status = Column(String(16), nullable=False)
    new_status = Column(String(16), nullable=False)
    previous_primary = Column(Boolean, nullable=False)
    new_primary = Column(Boolean, nullable=False)
    previous_public = Column(Boolean, nullable=False)
    new_public = Column(Boolean, nullable=False)
    argument = Column(Text, nullable=False)
    revision_reason = Column(Text)
    evidence_snapshot = Column(JSON, nullable=False)
    transition_context = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=func.now())
    assertion = relationship("HistoricalAssertion", back_populates="decisions")
    editor = relationship("User")

class AssertionLink(Base):
    __tablename__ = "historical_assertion_links"
    __table_args__ = (
        ForeignKeyConstraint(["group_id","left_id"],["historical_assertions.group_id","historical_assertions.id"],ondelete="CASCADE",name="fk_assertion_link_left_group"),
        ForeignKeyConstraint(["group_id","right_id"],["historical_assertions.group_id","historical_assertions.id"],ondelete="CASCADE",name="fk_assertion_link_right_group"),
        CheckConstraint("left_id < right_id",name="ck_assertion_link_order"),
        CheckConstraint("kind IN ('alternative','contradiction','variant','compatible')",name="ck_assertion_link_kind"),
        UniqueConstraint("left_id","right_id",name="uq_assertion_link_pair"),
        Index("ix_assertion_links_right","right_id","left_id"),
    )

    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, nullable=False)
    left_id = Column(Integer, nullable=False)
    right_id = Column(Integer, nullable=False)
    kind = Column(String(20), nullable=False)
    note = Column(Text)

