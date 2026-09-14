"""Canonical geography attached to a stable historical entity."""
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, Float, ForeignKey, String
from sqlalchemy.orm import relationship

from database import Base


GEOGRAPHY_PRECISIONS = ("exact", "approximate", "settlement", "region")


class HistoricalEntityGeography(Base):
    """One canonical map position for a church or place entity.

    Coordinates belong to the stable entity rather than to an Article so that
    several publications about the same church/place cannot disagree merely
    because they are separate publication records.
    """

    __tablename__ = "historical_entity_geography"
    __table_args__ = (
        CheckConstraint(
            "latitude >= -90 AND latitude <= 90",
            name="ck_historical_entity_geography_latitude",
        ),
        CheckConstraint(
            "longitude >= -180 AND longitude <= 180",
            name="ck_historical_entity_geography_longitude",
        ),
        CheckConstraint(
            "precision IN ('exact', 'approximate', 'settlement', 'region')",
            name="ck_historical_entity_geography_precision",
        ),
    )

    entity_id = Column(
        ForeignKey("historical_entities.id", ondelete="CASCADE"),
        primary_key=True,
    )
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    label = Column(String(255), nullable=True)
    precision = Column(String(24), nullable=False, default="approximate")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    entity = relationship("HistoricalEntity", back_populates="geography")

    def __repr__(self):
        return (
            f"<HistoricalEntityGeography entity={self.entity_id} "
            f"lat={self.latitude} lon={self.longitude}>"
        )
