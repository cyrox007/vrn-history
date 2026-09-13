from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import relationship

from database import Base


class ArticleRevision(Base):
    """Immutable snapshot of a successfully saved article state."""

    __tablename__ = "article_revisions"
    __table_args__ = (
        Index("ix_article_revisions_article_created", "article_id", "created_at", "id"),
        Index("ix_article_revisions_user_created", "user_id", "created_at", "id"),
    )

    id = Column(Integer, primary_key=True)
    article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    username = Column(String(80), nullable=False, default="unknown")
    reason = Column(String(32), nullable=False, default="update")
    article_version = Column(String(80), nullable=True)
    snapshot = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    article = relationship("Article")
    user = relationship("User")

    def __repr__(self):
        return f"<ArticleRevision article={self.article_id} revision={self.id}>"
