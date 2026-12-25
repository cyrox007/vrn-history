"""Source-backed dated geographic observations, independent of legacy canonical coordinates."""
from datetime import datetime
from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey,
                        Index, Integer, JSON, String, Text, UniqueConstraint, false)
from database import Base

KINDS = {
    "position": "Историческое местоположение",
    "name": "Историческое название",
    "disappearance": "Исчезновение поселения",
    "affiliation": "Административная принадлежность",
    "diocese_boundary": "Граница епархии",
    "deanery_boundary": "Граница благочиния",
    "historical_map": "Историческая карта",
}
BOUNDARIES = ("diocese_boundary", "deanery_boundary")
PRECISIONS = {
    "exact": "Точная по источнику", "approximate": "Приблизительная",
    "settlement": "В пределах поселения", "region": "В пределах региона",
    "unknown": "Точность не установлена",
}

class HistoricalGeographyObservation(Base):
    __tablename__ = "historical_geography_observations"
    __table_args__ = (
        CheckConstraint("kind IN ('position','name','disappearance','affiliation','diocese_boundary','deanery_boundary','historical_map')", name="ck_geo_observation_kind"),
        CheckConstraint("precision IN ('exact','approximate','settlement','region','unknown')", name="ck_geo_observation_precision"),
        CheckConstraint("(start_year IS NULL AND end_year IS NULL) OR (start_year IS NOT NULL AND end_year IS NOT NULL AND start_year BETWEEN 1 AND 9999 AND end_year BETWEEN start_year AND 9999)", name="ck_geo_observation_years"),
        CheckConstraint("(latitude IS NULL AND longitude IS NULL AND kind <> 'position') OR (kind = 'position' AND latitude IS NOT NULL AND longitude IS NOT NULL AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180)", name="ck_geo_observation_point"),
        CheckConstraint("(kind = 'historical_map' AND map_page_revision IS NOT NULL AND map_page_revision > 0 AND map_page_sha256 IS NOT NULL AND length(map_page_sha256)=64) OR (kind <> 'historical_map' AND map_page_id IS NULL AND map_page_revision IS NULL AND map_page_sha256 IS NULL)", name="ck_geo_observation_map_binding"),
        CheckConstraint("version > 0", name="ck_geo_observation_version"),
        UniqueConstraint("fingerprint", name="uq_geo_observation_fingerprint"),
        Index("ix_geo_observation_entity_year", "entity_id", "start_year", "end_year", "id"),
    )
    id = Column(Integer, primary_key=True)
    entity_id = Column(ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(24), nullable=False)
    label = Column(String(255), nullable=False)
    start_year = Column(Integer)
    end_year = Column(Integer)
    precision = Column(String(24), nullable=False)
    latitude = Column(Float)
    longitude = Column(Float)
    # Explicit source-transcribed polyline; never connect points or close a polygon automatically.
    vertices = Column(JSON(none_as_null=True))
    map_page_id = Column(ForeignKey("archive_pages.id", name="fk_geo_observation_archive_page", ondelete="SET NULL"))
    map_page_revision = Column(Integer)
    map_page_sha256 = Column(String(64))
    map_page_locator = Column(String(96))
    citation_id = Column(ForeignKey("article_citations.id", ondelete="SET NULL"))
    source_article_id = Column(Integer, nullable=False)
    source_id = Column(Integer, nullable=False)
    citation_token = Column(String(64), nullable=False)
    citation_key = Column(String(36))
    source_pages = Column(String(80))
    source_quote = Column(Text)
    source_note = Column(Text)
    source_fingerprint = Column(String(64))
    source_title = Column(String(255))
    fingerprint = Column(String(64), nullable=False)
    active = Column(Boolean, nullable=False, default=False, server_default=false())
    version = Column(Integer, nullable=False, default=1, server_default="1")
    reviewed_by = Column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
