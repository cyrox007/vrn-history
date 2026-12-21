"""Reusable research sources and article-level citations."""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String,
    Text, UniqueConstraint, false,
)
from sqlalchemy.orm import backref, relationship

from database import Base


SOURCE_TYPES = ("archive", "publication", "web", "other")


class ResearchSource(Base):
    """Canonical bibliographic or archival source reusable across research objects."""

    __tablename__ = "research_sources"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('archive', 'publication', 'web', 'other')",
            name="ck_research_sources_type",
        ),
        UniqueConstraint("fingerprint", name="uq_research_sources_fingerprint"),
        Index("ix_research_sources_type_title", "source_type", "title", "id"),
        Index("ix_research_sources_archive_code", "archive_code", "id"),
    )

    id = Column(Integer, primary_key=True)
    source_type = Column(String(24), nullable=False, default="other")
    title = Column(String(255), nullable=False)
    publication = Column(String(255), nullable=True)
    publication_year = Column(Integer, nullable=True)
    issue = Column(String(80), nullable=True)
    archive_code = Column(String(160), nullable=True)
    url = Column(String(500), nullable=True)
    fingerprint = Column(String(64), nullable=False)
    legacy_backfill_only = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    citations = relationship("ArticleCitation", back_populates="source")

    def __repr__(self):
        return f"<ResearchSource {self.id} {self.title!r}>"


class ArticleCitation(Base):
    """A concrete article reference to a reusable source.

    Locator/note deliberately remain on the citation: two articles can cite the
    same archival unit or publication but point to different pages and explain
    its relevance differently.
    """

    __tablename__ = "article_citations"
    __table_args__ = (
        UniqueConstraint("article_id", "citation_key", name="uq_article_citation_key"),
        Index("ix_article_citations_article_position", "article_id", "position", "id"),
        Index("ix_article_citations_source", "source_id", "article_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id = Column(
        Integer,
        ForeignKey("research_sources.id", ondelete="RESTRICT"),
        nullable=False,
    )
    citation_key = Column(String(36), nullable=False, default=lambda: str(uuid4()))
    pages = Column(String(80), nullable=True)
    quote = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    position = Column(Integer, nullable=False, default=0)

    article = relationship(
        "Article",
        backref=backref(
            "citations",
            cascade="all, delete-orphan",
            order_by="ArticleCitation.position, ArticleCitation.id",
        ),
    )
    source = relationship("ResearchSource", back_populates="citations")
