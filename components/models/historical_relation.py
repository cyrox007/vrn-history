"""Canonical relations between stable historical entities."""
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from database import Base

# Направление всегда от родителя/восприемника к ребёнку/крестнику.
# Для симметричных отношений порядок задаётся стабильными ID.
GENEALOGY_TYPES = ("parent_of", "father_of", "mother_of", "spouse_of", "sibling_of", "godparent_of")
GENEALOGY_PARENT_TYPES = ("parent_of", "father_of", "mother_of")
GENEALOGY_SYMMETRIC_TYPES = ("spouse_of", "sibling_of")


class HistoricalRelation(Base):
    __tablename__ = "historical_relations"
    __table_args__ = (
        UniqueConstraint(
            "source_entity_id", "target_entity_id", "relation_type",
            name="uq_historical_relations_direction_type",
        ),
        Index("ix_historical_relations_source_type", "source_entity_id", "relation_type", "target_entity_id", "id"),
        Index("ix_historical_relations_target_type", "target_entity_id", "relation_type", "source_entity_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    source_entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False)
    target_entity_id = Column(Integer, ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False)
    relation_type = Column(String(40), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    source_entity = relationship("HistoricalEntity", foreign_keys=[source_entity_id], back_populates="outgoing_historical_relations")
    target_entity = relationship("HistoricalEntity", foreign_keys=[target_entity_id], back_populates="incoming_historical_relations")
    evidence = relationship("HistoricalRelationEvidence", back_populates="relation", cascade="all, delete-orphan", order_by="HistoricalRelationEvidence.id")


class HistoricalRelationEvidence(Base):
    __tablename__ = "historical_relation_evidence"
    __table_args__ = (
        UniqueConstraint("relation_id", "origin_article_id", name="uq_historical_relation_evidence_article"),
        CheckConstraint("article_citation_id IS NULL OR event_citation_id IS NULL", name="ck_relation_evidence_one_citation"),
        Index("ix_historical_relation_evidence_article", "origin_article_id", "relation_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    relation_id = Column(Integer, ForeignKey("historical_relations.id", ondelete="CASCADE"), nullable=False)
    origin_article_id = Column(Integer, ForeignKey("articles.id", ondelete="SET NULL"), nullable=True)
    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="SET NULL"), nullable=True)
    article_citation_id = Column(Integer, ForeignKey("article_citations.id", ondelete="SET NULL"), nullable=True)
    event_citation_id = Column(Integer, ForeignKey("event_citations.id", ondelete="SET NULL"), nullable=True)
    note = Column(String(255), nullable=True)
    evidence_text = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    relation = relationship("HistoricalRelation", back_populates="evidence")
    origin_article = relationship("Article")
    source = relationship("ResearchSource")
    article_citation = relationship("ArticleCitation", primaryjoin="and_(HistoricalRelationEvidence.article_citation_id == ArticleCitation.id, HistoricalRelationEvidence.source_id == ArticleCitation.source_id)", foreign_keys=[article_citation_id], viewonly=True)
    event_citation = relationship("EventCitation", primaryjoin="and_(HistoricalRelationEvidence.event_citation_id == EventCitation.id, HistoricalRelationEvidence.source_id == EventCitation.source_id)", foreign_keys=[event_citation_id], viewonly=True)
