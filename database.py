# database.py
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, scoped_session
from sqlalchemy.pool import QueuePool

from setting import config

# Создание движка с пулом соединений
engine = create_engine(
    config.database_url(),
    poolclass=QueuePool,
    pool_size=10,           # ← увеличено
    max_overflow=5,
    pool_pre_ping=True,      # ✅ Главное — защита от разрывов
    pool_recycle=300,        # ✅ Против таймаутов
    pool_timeout=30,
    # Не выводить бинарные оригиналы и другие значения bind-параметров в ORM-журналы.
    hide_parameters=True,
    echo=False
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