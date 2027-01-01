"""One versioned public-unsafe (admin-only) settings row; never stores credentials."""
from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Integer, String, event, insert
from database import Base


class SystemMailSettings(Base):
    __tablename__ = 'system_mail_settings'
    __table_args__ = (
        CheckConstraint('id = 1', name='ck_system_mail_singleton'),
        CheckConstraint('revision >= 0', name='ck_system_mail_revision'),
        CheckConstraint("(security = 'ssl' AND port = 465) OR (security = 'starttls' AND port = 587)",
                        name='ck_system_mail_tls_port'),
    )
    id = Column(Integer, primary_key=True, autoincrement=False)
    revision = Column(Integer, nullable=False, default=0)
    enabled = Column(Boolean, nullable=False, default=False)
    host = Column(String(253), nullable=False, default='')
    port = Column(Integer, nullable=False, default=465)
    security = Column(String(8), nullable=False, default='ssl')
    sender = Column(String(254), nullable=False, default='')
    last_test_at = Column(DateTime(timezone=False), nullable=True)


@event.listens_for(SystemMailSettings.__table__, 'after_create')
def _seed_system_mail(table, connection, **kwargs):
    connection.execute(insert(table).values(id=1, revision=0, enabled=False, host='', port=465,
                                            security='ssl', sender=''))
