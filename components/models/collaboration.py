from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from database import Base


class ArticleDraft(Base):
    """Per-user autosave snapshot that never mutates the published Article row."""

    __tablename__ = "article_drafts"
    __table_args__ = (
        Index("ix_article_drafts_article_user", "article_id", "user_id"),
        Index("ix_article_drafts_updated_at", "updated_at"),
    )

    id = Column(Integer, primary_key=True)
    draft_key = Column(String(160), nullable=False, unique=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    article_id = Column(Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=True)
    draft_token = Column(String(64), nullable=True)
    payload = Column(JSON, nullable=False, default=dict)
    base_updated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    user = relationship("User")
    article = relationship("Article")

    @classmethod
    def key_for(cls, user_id: int, article_id=None, draft_token=None) -> str:
        if article_id is not None:
            return f"article:{int(article_id)}:user:{int(user_id)}"
        token = (draft_token or "").strip()
        if not token:
            raise ValueError("Для новой статьи требуется draft_token")
        return f"new:{token}:user:{int(user_id)}"

    @classmethod
    def get_for(cls, db_session, user_id: int, article_id=None, draft_token=None):
        key = cls.key_for(user_id, article_id=article_id, draft_token=draft_token)
        return db_session.query(cls).filter(cls.draft_key == key).first()

    @classmethod
    def save_for(
        cls,
        db_session,
        user_id: int,
        payload: dict,
        article_id=None,
        draft_token=None,
        base_updated_at=None,
    ):
        key = cls.key_for(user_id, article_id=article_id, draft_token=draft_token)
        draft = db_session.query(cls).filter(cls.draft_key == key).first()
        if draft is None:
            draft = cls(
                draft_key=key,
                user_id=user_id,
                article_id=article_id,
                draft_token=draft_token,
            )
            db_session.add(draft)
        draft.payload = payload or {}
        draft.base_updated_at = base_updated_at
        draft.updated_at = datetime.utcnow()
        db_session.flush()
        return draft

    @classmethod
    def delete_for(cls, db_session, user_id: int, article_id=None, draft_token=None):
        try:
            key = cls.key_for(user_id, article_id=article_id, draft_token=draft_token)
        except ValueError:
            return 0
        return db_session.query(cls).filter(cls.draft_key == key).delete(
            synchronize_session=False
        )


class UserActivity(Base):
    """Persistent audit trail of meaningful authenticated administrative actions."""

    __tablename__ = "user_activity"
    __table_args__ = (
        Index("ix_user_activity_created_at", "created_at"),
        Index("ix_user_activity_user_created", "user_id", "created_at"),
        Index(
            "ix_user_activity_entity_created",
            "entity_type",
            "entity_id",
            "created_at",
        ),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    actor_username = Column(String(80), nullable=False)
    action = Column(String(80), nullable=False)
    entity_type = Column(String(50), nullable=True)
    entity_id = Column(Integer, nullable=True)
    description = Column(Text, nullable=True)
    changes = Column(JSON, nullable=True)
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    user = relationship("User")
