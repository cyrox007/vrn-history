"""Private researcher records; canonical history is never stored here."""
from datetime import datetime
from sqlalchemy import (Column, Integer, String, Text, DateTime, JSON, ForeignKey,
    ForeignKeyConstraint, UniqueConstraint, CheckConstraint, Index)
from database import Base


class ResearchCollection(Base):
    __tablename__ = 'research_collections'
    __table_args__ = (UniqueConstraint('id', 'owner_id', name='uq_research_collection_owner'),
                      UniqueConstraint('owner_id', 'name', name='uq_research_collection_name'))
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name = Column(String(120), nullable=False)
    version = Column(Integer, nullable=False, default=1)


class ResearchWorkspaceItem(Base):
    __tablename__ = 'research_workspace_items'
    __table_args__ = (
        ForeignKeyConstraint(['collection_id', 'owner_id'], ['research_collections.id', 'research_collections.owner_id'],
                             name='fk_research_item_collection_owner', ondelete='CASCADE'),
        CheckConstraint("kind IN ('favorite','note','query','bibliography','subscription')", name='ck_research_item_kind'),
        CheckConstraint("(target_kind IS NULL AND target_id IS NULL) OR (target_kind IS NOT NULL AND target_id IS NOT NULL AND target_kind IN ('article','entity','source') AND target_id > 0)", name='ck_research_item_target'),
        Index('ix_research_item_owner_kind', 'owner_id', 'kind', 'id'),
        Index('ix_research_item_collection', 'collection_id', 'owner_id'),
    )
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    collection_id = Column(Integer, nullable=True)
    kind = Column(String(16), nullable=False)
    target_kind = Column(String(12), nullable=True)
    target_id = Column(Integer, nullable=True)
    title = Column(String(160), nullable=False)
    text = Column(Text, nullable=False, default='')
    filters = Column(JSON, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
