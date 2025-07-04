# database.py
from sqlalchemy import create_engine, Column, Integer, String
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, scoped_session
from sqlalchemy.pool import QueuePool

from setting import config

# Создание движка с пулом соединений
engine = create_engine(
    config.database_url(),
    poolclass=QueuePool,
    pool_size=5,
    max_overflow=2,
    echo=False  # Установи True для дебага SQL-запросов
)

# Настройка фабрики сессий
SessionFactory = sessionmaker(bind=engine)

# Локальная сессия для Flask
db_session = scoped_session(SessionFactory)

# Базовый класс для моделей
Base = declarative_base()


def init_db():
    """Создаёт все таблицы"""
    from components.models.user import User  # Импорт моделей
    Base.metadata.create_all(bind=engine)