"""Публичные ссылки проекта: единственная редактируемая запись."""
from sqlalchemy import CheckConstraint, Column, Integer, String, event, insert

from database import Base


DEFAULT_TELEGRAM = "https://t.me/genealogiya_i_cerkov_tg"
DEFAULT_VK = "https://vk.com/public217193021"


class SocialLinks(Base):
    __tablename__ = "social_links"
    __table_args__ = (CheckConstraint("id = 1", name="ck_social_links_singleton"),)

    id = Column(Integer, primary_key=True, autoincrement=False)
    telegram_url = Column(String(256), nullable=False, default=DEFAULT_TELEGRAM)
    vk_url = Column(String(256), nullable=False, default=DEFAULT_VK)


@event.listens_for(SocialLinks.__table__, "after_create")
def _seed_social_links(table, connection, **kwargs):
    connection.execute(insert(table).values(id=1, telegram_url=DEFAULT_TELEGRAM, vk_url=DEFAULT_VK))
