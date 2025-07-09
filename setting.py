import os
from dotenv import load_dotenv
from werkzeug.utils import secure_filename

load_dotenv()

class Config:
    # Секретный ключ
    SECRET_KEY = os.getenv("SECRET_KEY", "fallback-secret-key-for-development")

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


    # Настройки аватаров
    FULL_AVATARS_PATH = os.path.join(BASE_DIR, 'static', 'uploads', 'us_avatars')
    AVATAR_DIR = 'uploads/us_avatars/'

    UPLOAD_FOLDER = 'static/uploads/previews'  # или абсолютный путь
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

    def allowed_file(filename):
        return '.' in filename and \
            filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


config = Config()