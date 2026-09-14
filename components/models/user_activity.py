from datetime import datetime, timezone

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import relationship

from database import Base


def utcnow_naive():
    """UTC-naive value compatible with the existing PostgreSQL column."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class UserActivity(Base):
    __tablename__ = "user_activity"
    __table_args__ = (
        Index("ix_user_activity_created_at", "created_at", "id"),
        Index("ix_user_activity_user_created", "user_id", "created_at", "id"),
        Index("ix_user_activity_action_created", "action", "created_at", "id"),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    username = Column(String(80), nullable=False)
    action = Column(String(80), nullable=False)
    entity_type = Column(String(50), nullable=True)
    entity_id = Column(Integer, nullable=True)
    description = Column(Text, nullable=True)
    changes = Column(JSON, nullable=False, default=dict)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)

    user = relationship("User")

    def __repr__(self):
        return f"<UserActivity {self.id} {self.action}>"
