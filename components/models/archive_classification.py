"""Служебное описание архивной единицы, без изменения библиографии."""
from sqlalchemy import Boolean, false, CheckConstraint, Column, ForeignKey, Index, Integer, String
from database import Base

DOCUMENT_KINDS = {
    "vev": "Воронежские епархиальные ведомости",
    "metric": "Метрическая книга",
    "clergy": "Клировая ведомость",
    "confession": "Исповедная ведомость",
    "decree": "Указ",
    "photo": "Фотография",
    "map": "Карта",
    "other": "Другой документ",
}
HIERARCHY_FIELDS = ("repository", "fund", "inventory", "file_number")
KIND_CHECK = "kind IN (" + ", ".join("'" + k + "'" for k in DOCUMENT_KINDS) + ")"


class ArchiveClassification(Base):
    __tablename__ = "archive_classifications"
    __table_args__ = (
        CheckConstraint(KIND_CHECK, name="ck_archive_classifications_kind"),
        CheckConstraint("version > 0", name="ck_archive_classifications_version"),
        Index("ix_archive_classifications_kind_source", "kind", "source_id"),
        Index("ix_archive_classifications_hierarchy", "repository", "fund", "inventory", "file_number"),
    )

    source_id = Column(Integer, ForeignKey("research_sources.id", ondelete="RESTRICT"), primary_key=True)
    kind = Column(String(24), nullable=False)
    repository = Column(String(120), nullable=True)
    fund = Column(String(80), nullable=True)
    inventory = Column(String(80), nullable=True)
    file_number = Column(String(80), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    is_public = Column(Boolean, nullable=False, default=False, server_default=false())
