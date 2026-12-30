"""Reviewed, limited georeferencing of an exact historical map witness."""
from datetime import datetime
from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, JSON, Text, UniqueConstraint, false
from database import Base


class HistoricalMapCalibration(Base):
    __tablename__ = "historical_map_calibrations"
    __table_args__ = (
        UniqueConstraint("observation_id", "observation_version", "version", name="uq_map_calibration_revision"),
        CheckConstraint("observation_version > 0 AND version > 0", name="ck_map_calibration_versions"),
        CheckConstraint("width >= 100 AND height >= 100 AND width * height <= 20000000", name="ck_map_calibration_dimensions"),
        CheckConstraint("(crop_left IS NULL AND crop_top IS NULL AND crop_right IS NULL AND crop_bottom IS NULL) OR (crop_left IS NOT NULL AND crop_top IS NOT NULL AND crop_right IS NOT NULL AND crop_bottom IS NOT NULL AND crop_left >= 0 AND crop_top >= 0 AND crop_right <= width AND crop_bottom <= height AND crop_right - crop_left >= 100 AND crop_bottom - crop_top >= 100)", name="ck_map_calibration_crop"),
        CheckConstraint("south >= -85.05112878 AND north <= 85.05112878 AND south < north AND west >= -180 AND east <= 180 AND west < east", name="ck_map_calibration_bounds"),
        CheckConstraint("uncertainty_m >= 1 AND uncertainty_m <= 5000 AND residual_m >= 0 AND residual_m <= uncertainty_m", name="ck_map_calibration_uncertainty"),
    )
    id = Column(Integer, primary_key=True)
    observation_id = Column(ForeignKey("historical_geography_observations.id", ondelete="RESTRICT"), nullable=False)
    observation_version = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    crop_left = Column(Integer)
    crop_top = Column(Integer)
    crop_right = Column(Integer)
    crop_bottom = Column(Integer)
    controls = Column(JSON, nullable=False)
    basis = Column(Text, nullable=False)
    south = Column(Float, nullable=False)
    west = Column(Float, nullable=False)
    north = Column(Float, nullable=False)
    east = Column(Float, nullable=False)
    uncertainty_m = Column(Float, nullable=False)
    residual_m = Column(Float, nullable=False)
    active = Column(Boolean, nullable=False, default=False, server_default=false())
    reviewed_by = Column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
