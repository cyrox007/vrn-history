"""Private editorial narration bound to one exact persisted article revision."""
from datetime import datetime
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, Index,
                        Integer, LargeBinary, String, text)
from sqlalchemy.orm import deferred
from database import Base


class ArticleNarration(Base):
    __tablename__ = 'article_narrations'
    __table_args__ = (
        Index('ix_article_narrations_article_id', 'article_id','id'),
        Index('uq_article_narrations_pending', 'article_id', unique=True,
              postgresql_where=text("state='pending'"), sqlite_where=text("state='pending'")),
        Index('uq_article_narrations_published', 'article_id', unique=True,
              postgresql_where=text("state='published'"), sqlite_where=text("state='published'")),
        CheckConstraint("state IN ('pending','published','withdrawn','replaced','rejected')",name='ck_narration_state'),
        CheckConstraint("media_type IN ('audio/wav','audio/mpeg')",name='ck_narration_mime'),
        CheckConstraint("byte_size BETWEEN 1 AND 6291456 AND duration_ms BETWEEN 100 AND 1800000",name='ck_narration_bounds'),
        CheckConstraint("length(sha256)=64 AND length(article_digest)=64",name='ck_narration_digest'),
        CheckConstraint("((state IN ('pending','published') AND audio_data IS NOT NULL AND length(audio_data)=byte_size) OR (state IN ('withdrawn','replaced','rejected') AND audio_data IS NULL))",name='ck_narration_payload_state'),
        CheckConstraint("state <> 'published' OR reviewed_at IS NOT NULL",name='ck_narration_review'),
    )
    id=Column(Integer,primary_key=True)
    article_id=Column(Integer,ForeignKey('articles.id',ondelete='CASCADE'),nullable=False)
    uploaded_by=Column(Integer,ForeignKey('users.id',ondelete='SET NULL'))
    reviewed_by=Column(Integer,ForeignKey('users.id',ondelete='SET NULL'))
    article_updated_at=Column(DateTime,nullable=True)
    article_digest=Column(String(64),nullable=False)
    media_type=Column(String(24),nullable=False)
    byte_size=Column(Integer,nullable=False)
    duration_ms=Column(Integer,nullable=False)
    sha256=Column(String(64),nullable=False)
    audio_data=deferred(Column(LargeBinary,nullable=True))
    state=Column(String(16),nullable=False,default='pending',server_default='pending')
    created_at=Column(DateTime,nullable=False,default=datetime.utcnow)
    reviewed_at=Column(DateTime,nullable=True)
    retired_at=Column(DateTime,nullable=True)
