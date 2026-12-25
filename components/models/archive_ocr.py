"""Закрытое задание OCR и транскрипция конкретной версии скана."""
from datetime import datetime

from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, JSON, String, Text, UniqueConstraint)
from sqlalchemy.orm import deferred

from database import Base


class ArchiveOCR(Base):
    __tablename__ = 'archive_ocr'
    __table_args__ = (
        CheckConstraint('revision > 0 AND attempts >= 0', name='ck_archive_ocr_version'),
        CheckConstraint('queue_generation > 0', name='ck_archive_ocr_queue_generation'),
        CheckConstraint('review_version >= 0', name='ck_archive_ocr_review_version'),
        CheckConstraint("status IN ('queued','running','recognized','reviewed','failed','obsolete')", name='ck_archive_ocr_status'),
        Index('ix_archive_ocr_queue', 'status', 'lease_until', 'created_at'),
    )
    page_id = Column(Integer, ForeignKey('archive_pages.id', ondelete='RESTRICT'), primary_key=True)
    revision = Column(Integer, primary_key=True)
    scan_sha256 = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default='queued')
    attempts = Column(Integer, nullable=False, default=0)
    queue_generation = Column(Integer, nullable=False, default=1, server_default='1')
    lease_token = Column(String(32))
    lease_until = Column(DateTime)
    error_code = Column(String(40))
    engine = Column(String(80))
    ocr_profile = Column(String(24))  # NULL: профиль не сохранялся до этой миграции
    model_provenance = Column(JSON)
    raw_text = deferred(Column(Text))
    reviewed_text = deferred(Column(Text))
    normalized_text = deferred(Column(Text))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    review_version = Column(Integer, nullable=False, default=0, server_default='0')
    reviewed_at = Column(DateTime)
    reviewed_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))

    # Reviewed without machine output: preserve the actual failure as provenance.
    MANUAL_FAILURE_CODES = ('engine_failed', 'lease_expired', 'model_missing', 'model_unverified', 'profile_unsupported')

    @property
    def manual_transcription(self):
        return self.status == 'reviewed' and self.engine is None and self.error_code in self.MANUAL_FAILURE_CODES


class ArchiveOCRReview(Base):
    """Неизменяемый снимок ручной проверки одной версии скана."""
    __tablename__ = 'archive_ocr_reviews'
    __table_args__ = (
        ForeignKeyConstraint(['page_id', 'revision'], ['archive_ocr.page_id', 'archive_ocr.revision'], ondelete='RESTRICT'),
        CheckConstraint('review_version > 0', name='ck_archive_ocr_reviews_version'),
    )
    page_id = Column(Integer, primary_key=True)
    revision = Column(Integer, primary_key=True)
    review_version = Column(Integer, primary_key=True)
    text = deferred(Column(Text, nullable=False))
    reason = Column(String(255), nullable=False)
    reviewed_at = Column(DateTime, nullable=False)
    reviewed_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))
    reviewer_name = Column(String(255))


class ArchiveOCRFragment(Base):
    """Точная цитата подтверждённого текста и рамка на неизменяемом оригинале."""
    __tablename__ = 'archive_ocr_fragments'
    __table_args__ = (
        ForeignKeyConstraint(['page_id', 'revision', 'review_version'],
                             ['archive_ocr_reviews.page_id', 'archive_ocr_reviews.revision', 'archive_ocr_reviews.review_version'],
                             ondelete='RESTRICT'),
        CheckConstraint('x >= 0 AND y >= 0 AND width > 0 AND height > 0', name='ck_archive_ocr_fragments_box'),
        CheckConstraint('text_start >= 0 AND text_end > text_start', name='ck_archive_ocr_fragments_range'),
        UniqueConstraint('page_id','revision','review_version','x','y','width','height','text_start','text_end',
                         name='uq_archive_ocr_fragments_exact'),
        Index('ix_archive_ocr_fragments_review', 'page_id','revision','review_version','id'),
    )
    id = Column(Integer, primary_key=True)
    page_id = Column(Integer, nullable=False)
    revision = Column(Integer, nullable=False)
    review_version = Column(Integer, nullable=False)
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    text_start = Column(Integer, nullable=False)
    text_end = Column(Integer, nullable=False)
    quote = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))
