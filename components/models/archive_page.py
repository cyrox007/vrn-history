"""Страница электронной копии существующего библиографического источника."""
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey,
                        Index, Integer, LargeBinary, String, UniqueConstraint, false)
from sqlalchemy.orm import deferred, relationship

from database import Base


class ArchivePage(Base):
    __tablename__ = "archive_pages"
    __table_args__ = (
        UniqueConstraint("source_id", "locator", name="uq_archive_pages_source_locator"),
        UniqueConstraint("source_id", "position", name="uq_archive_pages_source_position"),
        Index("ix_archive_pages_source_public_position", "source_id", "is_public", "position"),
        CheckConstraint("position > 0", name="ck_archive_pages_position"),
        CheckConstraint("length(locator) > 0", name="ck_archive_pages_locator"),
        CheckConstraint("byte_size > 0 AND byte_size <= 6291456", name="ck_archive_pages_size"),
        CheckConstraint("length(scan_data) = byte_size AND length(sha256) = 64",
                        name="ck_archive_pages_integrity_metadata"),
        CheckConstraint("width > 0 AND height > 0 AND width * height <= 20000000",
                        name="ck_archive_pages_dimensions"),
        CheckConstraint("media_type IN ('image/jpeg','image/png','image/webp')",
                        name="ck_archive_pages_media_type"),
    )

    id = Column(Integer, primary_key=True)
    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False)
    locator = Column(String(96), nullable=False)
    position = Column(Integer, nullable=False)
    media_type = Column(String(24), nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    byte_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    # Отдельная от метаданных выборка: обычный список не читает сканы.
    scan_data = deferred(Column(LargeBinary, nullable=False))
    is_public = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    source = relationship("ResearchSource")
