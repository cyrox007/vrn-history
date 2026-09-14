"""Structured historical data attached to published articles."""
from sqlalchemy import (
    Column, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base
from components.models.historical_entity import HistoricalEntity


ARTICLE_KINDS = ("article", "person", "temple")
RELATION_TYPES = (
    "served_at", "associated_with", "relative", "mentioned_with",
    "dedicated_to", "located_in",
)


class ArticleProfile(Base):
    """One-to-one research passport attached to a publication.

    ``entity_id`` links the publication-level research assertions to a stable
    HistoricalEntity. The legacy profile fields remain authoritative for the
    article itself during the gradual migration to the entity/event model.
    """

    __tablename__ = "article_profiles"

    article_id = Column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id = Column(
        Integer,
        ForeignKey("historical_entities.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kind = Column(String(24), nullable=False, default="article")
    alternate_names = Column(Text, nullable=True)
    birth_date = Column(Date, nullable=True)
    death_date = Column(Date, nullable=True)
    church_rank = Column(String(120), nullable=True)
    secular_name = Column(String(255), nullable=True)
    location = Column(String(255), nullable=True)
    founded_year = Column(Integer, nullable=True)
    closed_year = Column(Integer, nullable=True)
    current_state = Column(String(120), nullable=True)

    article = relationship("Article", back_populates="profile")
    entity = relationship(HistoricalEntity, back_populates="article_profiles")


class ArticleSource(Base):
    """Archival or bibliographic source supporting an article."""

    __tablename__ = "article_sources"
    __table_args__ = (
        Index("ix_article_sources_article_position", "article_id", "position", "id"),
    )

    id = Column(Integer, primary_key=True)
    article_id = Column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    title = Column(String(255), nullable=False)
    publication = Column(String(255), nullable=True)
    publication_year = Column(Integer, nullable=True)
    issue = Column(String(80), nullable=True)
    pages = Column(String(80), nullable=True)
    archive_code = Column(String(160), nullable=True)
    url = Column(String(500), nullable=True)
    note = Column(Text, nullable=True)
    position = Column(Integer, nullable=False, default=0)

    article = relationship("Article", back_populates="sources")


class ArticleRelation(Base):
    """Typed, directional link between two article passports."""

    __tablename__ = "article_relations"
    __table_args__ = (
        UniqueConstraint(
            "article_id", "related_article_id", "relation_type",
            name="uq_article_relations_direction_type",
        ),
        Index("ix_article_relations_related", "related_article_id", "relation_type"),
    )

    id = Column(Integer, primary_key=True)
    article_id = Column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    related_article_id = Column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    relation_type = Column(String(40), nullable=False)
    note = Column(String(255), nullable=True)

    article = relationship(
        "Article", foreign_keys=[article_id], back_populates="outgoing_relations"
    )
    related_article = relationship(
        "Article", foreign_keys=[related_article_id], back_populates="incoming_relations"
    )
