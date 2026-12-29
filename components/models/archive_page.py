"""Страница электронной копии существующего библиографического источника."""
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey,
                        Index, Integer, LargeBinary, String, UniqueConstraint, false)
from sqlalchemy.orm import deferred, relationship

from database import Base


class ArchiveDjVuDocument(Base):
    """Точный приватный исходный файл, дедуплицированный по SHA-256."""
    __tablename__ = "archive_djvu_documents"
    __table_args__ = (
        CheckConstraint("length(sha256) = 64 AND byte_size > 0 AND byte_size <= 6291456 AND length(data) = byte_size",
                        name="ck_archive_djvu_integrity"),
        CheckConstraint("page_count BETWEEN 1 AND 100", name="ck_archive_djvu_count"),
    )
    sha256 = Column(String(64), primary_key=True)
    byte_size = Column(Integer, nullable=False)
    page_count = Column(Integer, nullable=False)
    data = deferred(Column(LargeBinary, nullable=False))


class ArchivePage(Base):
    __tablename__ = "archive_pages"
    __table_args__ = (
        UniqueConstraint("source_id", "locator", name="uq_archive_pages_source_locator"),
        UniqueConstraint("source_id", "position", name="uq_archive_pages_source_position"),
        Index("ix_archive_pages_source_public_position", "source_id", "is_public", "position"),
        CheckConstraint("position > 0", name="ck_archive_pages_position"),
        CheckConstraint("revision > 0", name="ck_archive_pages_revision"),
        CheckConstraint("length(locator) > 0", name="ck_archive_pages_locator"),
        CheckConstraint("byte_size > 0 AND byte_size <= 6291456", name="ck_archive_pages_size"),
        CheckConstraint("length(scan_data) = byte_size AND length(sha256) = 64",
                        name="ck_archive_pages_integrity_metadata"),
        CheckConstraint("width > 0 AND height > 0 AND width * height <= 20000000",
                        name="ck_archive_pages_dimensions"),
        CheckConstraint("media_type IN ('image/jpeg','image/png','image/webp')",
                        name="ck_archive_pages_media_type"),
        CheckConstraint("(djvu_sha256 IS NULL AND djvu_page IS NULL) OR (djvu_sha256 IS NOT NULL AND djvu_page IS NOT NULL AND djvu_page BETWEEN 1 AND 100)",
                        name="ck_archive_pages_djvu"),
    )

    id = Column(Integer, primary_key=True)
    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), nullable=False)
    locator = Column(String(96), nullable=False)
    position = Column(Integer, nullable=False)
    djvu_sha256 = Column(String(64), ForeignKey("archive_djvu_documents.sha256", ondelete="RESTRICT", name="fk_archive_pages_djvu"), nullable=True)
    djvu_page = Column(Integer, nullable=True)
    media_type = Column(String(24), nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    byte_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    # Отдельная от метаданных выборка: обычный список не читает сканы.
    scan_data = deferred(Column(LargeBinary, nullable=False))
    is_public = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    revision = Column(Integer, nullable=False, default=1, server_default="1")
    source = relationship("ResearchSource")


class ArchivePageRevision(Base):
    """Неизменяемый предыдущий оригинал; его выдача доступна лишь администратору."""
    __tablename__ = "archive_page_revisions"
    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_archive_page_revisions_revision"),
        CheckConstraint("byte_size > 0 AND byte_size <= 6291456", name="ck_archive_page_revisions_size"),
        CheckConstraint("length(scan_data) = byte_size AND length(sha256) = 64",
                        name="ck_archive_page_revisions_integrity"),
        CheckConstraint("width > 0 AND height > 0 AND width * height <= 20000000",
                        name="ck_archive_page_revisions_dimensions"),
        CheckConstraint("media_type IN ('image/jpeg','image/png','image/webp')",
                        name="ck_archive_page_revisions_media_type"),
        CheckConstraint("(djvu_sha256 IS NULL AND djvu_page IS NULL) OR (djvu_sha256 IS NOT NULL AND djvu_page IS NOT NULL AND djvu_page BETWEEN 1 AND 100)",
                        name="ck_archive_page_revisions_djvu"),
    )
    page_id = Column(Integer, ForeignKey("archive_pages.id", ondelete="RESTRICT"), primary_key=True)
    revision = Column(Integer, primary_key=True)
    djvu_sha256 = Column(String(64), ForeignKey("archive_djvu_documents.sha256", ondelete="RESTRICT", name="fk_archive_page_revisions_djvu"), nullable=True)
    djvu_page = Column(Integer, nullable=True)
    media_type = Column(String(24), nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    byte_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    scan_data = deferred(Column(LargeBinary, nullable=False))
    was_public = Column(Boolean, nullable=False)
    replaced_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # Имя/ID инициатора остаётся в атомарном штатном аудите.
    reason = Column(String(255), nullable=False)
