import os
from dotenv import load_dotenv
from flask_caching import Cache
from redis import Redis

load_dotenv()

import os
from functools import lru_cache

class Config:
    # Секретный ключ
    SECRET_KEY = os.getenv("SECRET_KEY", "fallback-secret-key-for-development")
    ADMIN_ROUTE_PREFIX = os.getenv('ADMIN_ROUTE_PREFIX', '/x321/dashboard')

    # Путь к проекту
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

    # Конфигурация базы данных
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_NAME = os.getenv("DB_NAME", "vrn_history")
    DB_USER = os.getenv("DB_USER", "postgres")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "postgres")
    
    def database_url(self, async_mode=False):
        driver = "postgresql+asyncpg" if async_mode else "postgresql"
        return f"{driver}://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"

    # Redis
    REDIS_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    redis = Redis()

    # Настройки загрузки файлов
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", os.path.join(BASE_DIR, 'static', 'uploads', 'previews'))
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

    @classmethod
    def allowed_file(cls, filename: str) -> bool:
        return '.' in filename and \
            filename.rsplit('.', 1)[1].lower() in cls.ALLOWED_EXTENSIONS

    # Папки для хранения медиа
    AVATARS_FOLDER = os.getenv("AVATARS_FOLDER", os.path.join(BASE_DIR, 'static', 'uploads', 'us_avatars'))
    AVATARS_URL = '/static/uploads/us_avatars/'

    # Режим отладки
    DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1", "on")

    # Настройки логирования
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_FILE = os.getenv("LOG_FILE", os.path.join(BASE_DIR, "logs", "app.log"))


config = Config()

# Инициализируем кэш
cache = Cache()