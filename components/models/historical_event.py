"""Historical events and reviewable extraction suggestions."""
from datetime import datetime

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import backref, relationship

from database import Base


PARISH_EVENT_LABELS = {
    "parish_appointment": "Назначение", "parish_service": "Служение",
    "parish_service_period": "Засвидетельствованный период служения",
    "parish_transfer": "Перевод", "parish_construction": "Строительство",
    "parish_dedication": "Посвящение / освящение", "parish_affiliation": "Приписной храм",
    "parish_school": "Школа", "parish_population": "Численность", "parish_photo": "Фотография",
}

EVENT_TYPES = (
    "birth", "death", "ordination", "appointment", "service",
    "founded", "consecrated", "closed", "destroyed", "restored", "other",
    *PARISH_EVENT_LABELS,
)
DATE_QUALIFIERS = ("exact", "circa", "before", "after", "between", "unknown")
SUGGESTION_TYPES = ("profile", "event", "relation", "citation", "assertion", "ocr_entity")
SUGGESTION_STATUSES = ("pending", "accepted", "rejected", "stale", "deferred")


class HistoricalEvent(Base):
    """A historical fact with a partial/uncertain date that does not fake precision."""

    __tablename__ = "historical_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN (" + ",".join(repr(kind) for kind in EVENT_TYPES) + ")",
            name="ck_historical_events_type",
        ),
        CheckConstraint(
            "date_qualifier IN ('exact','circa','before','after','between','unknown')",
            name="ck_historical_events_date_qualifier",
        ),
        CheckConstraint("start_month IS NULL OR (start_month >= 1 AND start_month <= 12)", name="ck_historical_events_start_month"),
        CheckConstraint("end_month IS NULL OR (end_month >= 1 AND end_month <= 12)", name="ck_historical_events_end_month"),
        CheckConstraint("start_day IS NULL OR (start_day >= 1 AND start_day <= 31)", name="ck_historical_events_start_day"),
        CheckConstraint("end_day IS NULL OR (end_day >= 1 AND end_day <= 31)", name="ck_historical_events_end_day"),
        Index("ix_historical_events_type_date", "event_type", "start_year", "start_month", "start_day", "id"),
        Index("ix_historical_events_origin_article", "origin_article_id", "id"),
        Index("ix_historical_events_place_entity", "place_entity_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    event_type = Column(String(32), nullable=False)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    date_qualifier = Column(String(16), nullable=False, default="unknown")
    start_year = Column(Integer, nullable=True)
    start_month = Column(Integer, nullable=True)
    start_day = Column(Integer, nullable=True)
    end_year = Column(Integer, nullable=True)
    end_month = Column(Integer, nullable=True)
    end_day = Column(Integer, nullable=True)
    place_text = Column(String(255), nullable=True)
    place_entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="SET NULL"), nullable=True)
    origin_article_id = Column(Integer, ForeignKey("articles.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    place_entity = relationship("HistoricalEntity", foreign_keys=[place_entity_id])
    origin_article = relationship(
        "Article",
        foreign_keys=[origin_article_id],
        backref=backref("origin_events", order_by="HistoricalEvent.start_year, HistoricalEvent.id"),
    )
    participants = relationship(
        "HistoricalEventParticipant",
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="HistoricalEventParticipant.id",
    )
    citations = relationship(
        "EventCitation",
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="EventCitation.position, EventCitation.id",
    )


class HistoricalEventParticipant(Base):
    __tablename__ = "historical_event_participants"
    __table_args__ = (
        UniqueConstraint("event_id", "entity_id", "role", name="uq_historical_event_participant"),
        Index("ix_historical_event_participants_entity", "entity_id", "event_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("historical_events.id", ondelete="CASCADE"), nullable=False)
    entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(40), nullable=False, default="subject")

    event = relationship("HistoricalEvent", back_populates="participants")
    entity = relationship("HistoricalEntity", backref=backref("event_participations", cascade="all, delete-orphan"))


class EventCitation(Base):
    __tablename__ = "event_citations"
    __table_args__ = (
        Index("ix_event_citations_event_position", "event_id", "position", "id"),
        Index("ix_event_citations_source", "source_id", "event_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("historical_events.id", ondelete="CASCADE"), nullable=False)
    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False)
    pages = Column(String(80), nullable=True)
    quote = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    position = Column(Integer, nullable=False, default=0)

    event = relationship("HistoricalEvent", back_populates="citations")
    source = relationship("ResearchSource")


class ResearchSuggestion(Base):
    """Candidate structured data extracted from article text and awaiting review."""

    __tablename__ = "research_suggestions"
    __table_args__ = (
        CheckConstraint("suggestion_type IN ('profile','event','relation','citation','assertion','ocr_entity','correction')", name="ck_research_suggestions_type"),
        CheckConstraint("status IN ('pending','accepted','rejected','stale','deferred')", name="ck_research_suggestions_status"),
        CheckConstraint("(suggestion_type = 'assertion' AND assertion_group_id IS NOT NULL) OR (suggestion_type <> 'assertion' AND assertion_group_id IS NULL)",name="ck_research_suggestions_assertion_group"),
        CheckConstraint("(suggestion_type = 'ocr_entity' AND ocr_fragment_id IS NOT NULL) OR (suggestion_type <> 'ocr_entity' AND ocr_fragment_id IS NULL)", name="ck_research_suggestions_ocr_fragment"),
        UniqueConstraint("article_id", "fingerprint", name="uq_research_suggestions_article_fingerprint"),
        Index("ix_research_suggestions_article_status", "article_id", "status", "id"),
        Index("ix_research_suggestions_status_confidence", "status", "confidence", "id"),
        Index("ix_research_suggestions_submitter", "submitted_by", "id"),
        Index("ix_research_suggestions_queue", "status", "suggestion_type", "article_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    article_id = Column(Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    suggestion_type = Column(String(16), nullable=False)
    target_key = Column(String(64), nullable=False)
    payload_json = Column(Text, nullable=False)
    evidence_text = Column(Text, nullable=False)
    confidence = Column(Integer, nullable=False, default=0)
    fingerprint = Column(String(64), nullable=False)
    extractor_version = Column(String(32), nullable=False)
    content_hash = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reviewed_at = Column(DateTime, nullable=True)
    reviewed_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    article = relationship("Article", backref=backref("research_suggestions", cascade="all, delete-orphan"))
    assertion_group_id = Column(Integer, ForeignKey("historical_assertion_groups.id", ondelete="RESTRICT"), nullable=True)
    ocr_fragment_id = Column(Integer, ForeignKey("archive_ocr_fragments.id", ondelete="RESTRICT"), nullable=True)
    version = Column(Integer, nullable=False, default=1, server_default="1")
    basis_hash = Column(String(64), nullable=True)
    decision_history = Column(JSON, nullable=True)
    assertion_group = relationship("HistoricalAssertionGroup")
    submitted_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewer = relationship("User", foreign_keys=[reviewed_by])