"""Stable identities for people, churches and places.

Article remains the publication layer. HistoricalEntity gives research objects a
stable identity that future events, citations, relations and geodata can point
to without depending on one particular article.
"""
from datetime import datetime

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base


ENTITY_KINDS = ("person", "church", "place")
PROFILE_TO_ENTITY_KIND = {
    "person": "person",
    "temple": "church",
}
ENTITY_TO_PROFILE_KIND = {
    "person": "person",
    "church": "temple",
}


class HistoricalEntity(Base):
    """Canonical identity shared by one or more historical publications.

    ArticleProfile continues to store publication-level research assertions.
    Canonical cross-publication data, such as map geography, hangs directly off
    this stable identity.
    """

    __tablename__ = "historical_entities"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('person', 'church', 'place')",
            name="ck_historical_entities_kind",
        ),
        UniqueConstraint("slug", name="uq_historical_entities_slug"),
        UniqueConstraint(
            "primary_article_id", "kind",
            name="uq_historical_entities_primary_article_kind",
        ),
        Index("ix_historical_entities_kind_name", "kind", "canonical_name", "id"),
        Index("ix_historical_entities_primary_article", "primary_article_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    kind = Column(String(24), nullable=False)
    canonical_name = Column(String(255), nullable=False)
    slug = Column(String(255), nullable=False)
    primary_article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    primary_article = relationship("Article", foreign_keys=[primary_article_id])
    article_profiles = relationship("ArticleProfile", back_populates="entity")
    geography = relationship(
        "HistoricalEntityGeography",
        back_populates="entity",
        uselist=False,
        cascade="all, delete-orphan",
        single_parent=True,
    )
    outgoing_historical_relations = relationship(
        "HistoricalRelation",
        foreign_keys="HistoricalRelation.source_entity_id",
        back_populates="source_entity",
        cascade="all, delete-orphan",
    )
    incoming_historical_relations = relationship(
        "HistoricalRelation",
        foreign_keys="HistoricalRelation.target_entity_id",
        back_populates="target_entity",
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<HistoricalEntity {self.kind}:{self.id} {self.canonical_name!r}>"
