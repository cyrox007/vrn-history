"""Public comments are deliberation, never evidence or article revisions."""
from datetime import datetime
from sqlalchemy import (Column,Integer,String,Text,DateTime,ForeignKey,CheckConstraint,
                        UniqueConstraint,Index)
from database import Base


class ArticleComment(Base):
    __tablename__="article_comments"
    __table_args__=(
        CheckConstraint("status IN ('pending','approved','rejected','withdrawn')",name="ck_article_comment_status"),
        UniqueConstraint("owner_id","article_id","fingerprint",name="uq_article_comment_submission"),
        Index("ix_article_comments_public","article_id","binding","status","id"),
        Index("ix_article_comments_owner","owner_id","created_at","id"),
        Index("ix_article_comments_moderation","status","id"),
    )
    id=Column(Integer,primary_key=True)
    article_id=Column(Integer,ForeignKey("articles.id",ondelete="CASCADE"),nullable=False)
    owner_id=Column(Integer,ForeignKey("users.id",ondelete="CASCADE"),nullable=False)
    binding=Column(String(64),nullable=False)
    fingerprint=Column(String(64),nullable=False)
    display_name=Column(String(60),nullable=False)
    body=Column(Text,nullable=False)
    status=Column(String(12),nullable=False,default="pending",server_default="pending")
    version=Column(Integer,nullable=False,default=1,server_default="1")
    created_at=Column(DateTime,nullable=False,default=datetime.utcnow)
    reviewed_by=Column(Integer,ForeignKey("users.id",ondelete="SET NULL"),nullable=True)
    reviewed_at=Column(DateTime,nullable=True)
