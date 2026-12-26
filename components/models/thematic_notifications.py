"""Private opt-in and deduplicated thematic email intentions (no provider credentials)."""
from datetime import datetime
from sqlalchemy import (Column,Integer,String,DateTime,Boolean,ForeignKey,UniqueConstraint,CheckConstraint,Index,false)
from database import Base


class ThematicEmailPreference(Base):
    __tablename__='thematic_email_preferences'
    owner_id=Column(Integer,ForeignKey('users.id',ondelete='CASCADE'),primary_key=True)
    enabled=Column(Boolean,nullable=False,default=False,server_default=false())
    enabled_at=Column(DateTime,nullable=True)
    email_binding=Column(String(64),nullable=True)
    cursor_at=Column(DateTime,nullable=True)
    cursor_id=Column(Integer,nullable=False,default=0)
    checked_at=Column(DateTime,nullable=True)


class ThematicEmailDelivery(Base):
    __tablename__='thematic_email_deliveries'
    __table_args__=(UniqueConstraint('owner_id','article_id',name='uq_thematic_email_owner_article'),
        CheckConstraint("status IN ('pending','sending','sent','suppressed','uncertain')",name='ck_thematic_email_status'),
        Index('ix_thematic_email_pending','status','id'),Index('ix_thematic_email_owner','owner_id','id'))
    id=Column(Integer,primary_key=True)
    owner_id=Column(Integer,ForeignKey('users.id',ondelete='CASCADE'),nullable=False)
    article_id=Column(Integer,ForeignKey('articles.id',ondelete='CASCADE'),nullable=False)
    status=Column(String(16),nullable=False,default='pending')
    created_at=Column(DateTime,nullable=False,default=datetime.utcnow)
    claimed_at=Column(DateTime,nullable=True)
    finished_at=Column(DateTime,nullable=True)
