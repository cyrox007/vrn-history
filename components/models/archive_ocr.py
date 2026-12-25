"""Закрытое задание OCR и транскрипция конкретной версии скана."""
from datetime import datetime

from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, Index,
                        Integer, String, Text)
from sqlalchemy.orm import deferred

from database import Base


class ArchiveOCR(Base):
    __tablename__ = 'archive_ocr'
    __table_args__ = (
        CheckConstraint('revision > 0 AND attempts >= 0', name='ck_archive_ocr_version'),
        CheckConstraint("status IN ('queued','running','recognized','reviewed','failed','obsolete')", name='ck_archive_ocr_status'),
        Index('ix_archive_ocr_queue', 'status', 'lease_until', 'created_at'),
    )
    page_id = Column(Integer, ForeignKey('archive_pages.id', ondelete='RESTRICT'), primary_key=True)
    revision = Column(Integer, primary_key=True)
    scan_sha256 = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default='queued')
    attempts = Column(Integer, nullable=False, default=0)
    lease_token = Column(String(32))
    lease_until = Column(DateTime)
    error_code = Column(String(40))
    engine = Column(String(80))
    raw_text = deferred(Column(Text))
    reviewed_text = deferred(Column(Text))
    normalized_text = deferred(Column(Text))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reviewed_at = Column(DateTime)
    reviewed_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))
