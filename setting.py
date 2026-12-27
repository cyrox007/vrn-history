import os
import re
from urllib.parse import urlsplit

from dotenv import load_dotenv
from flask_caching import Cache
from flask_wtf.csrf import CSRFProtect
from redis import Redis

load_dotenv()


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in ("true", "1", "on", "yes")


def project_path(value: str, base_dir: str) -> str:
    """Resolve relative application paths from the repository root, not cwd."""
    path = os.path.expanduser(value)
    if not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    return os.path.abspath(path)


class Config:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

    # Безопасность и административная панель
    DEBUG = env_bool("DEBUG", False)
    SECRET_KEY = os.getenv("SECRET_KEY") or (
        "development-only-secret-key-change-me" if DEBUG else None
    )
    ADMIN_ROUTE_PREFIX = os.getenv("ADMIN_ROUTE_PREFIX", "/x321/dashboard")
    REGISTRATION_ENABLED = env_bool("REGISTRATION_ENABLED", False)
    THEMATIC_TELEGRAM_ENABLED = env_bool("THEMATIC_TELEGRAM_ENABLED", False)
    ARTICLE_COMMENTS_ENABLED = env_bool("ARTICLE_COMMENTS_ENABLED", False)

    # Публичный canonical origin. SEO-URL нельзя собирать из request.host:
    # иначе www/non-www и схема reverse proxy дают поисковику разные canonical.
    PUBLIC_BASE_URL = os.getenv(
        "PUBLIC_BASE_URL", "https://genealogiya-i-cerkov.ru"
    ).rstrip("/")
    CANONICAL_HOST_REDIRECT_ENABLED = env_bool(
        "CANONICAL_HOST_REDIRECT_ENABLED", not DEBUG
    )

    # Подтверждение прав в Google Search Console и Яндекс Вебмастере.
    # Значения не являются секретами и могут оставаться пустыми на локальных
    # окружениях. Текущие production-токены сохранены как совместимые defaults.
    GOOGLE_SITE_VERIFICATION = os.getenv(
        "GOOGLE_SITE_VERIFICATION",
        "3hVkpKgkd4f1-dEHjlcoKncIfVRLy1xtzZzkUXgg9f0",
    ).strip()
    YANDEX_SITE_VERIFICATION = os.getenv(
        "YANDEX_SITE_VERIFICATION",
        "fe4a1c617f862f76",
    ).strip()

    # IndexNow is optional. When a key is configured the app exposes the
    # verification TXT at the canonical origin and notifies Yandex after
    # editorial publication changes.
    INDEXNOW_KEY = os.getenv("INDEXNOW_KEY", "").strip()
    INDEXNOW_ENDPOINT = os.getenv(
        "INDEXNOW_ENDPOINT", "https://yandex.com/indexnow"
    ).strip()
    INDEXNOW_TIMEOUT_SECONDS = max(
        0.5, float(os.getenv("INDEXNOW_TIMEOUT_SECONDS", "2.0"))
    )

    # A18: independent optional analytics, disabled unless explicitly enabled.
    ANALYTICS_FIRST_PARTY_ENABLED = env_bool("ANALYTICS_FIRST_PARTY_ENABLED", False)
    ANALYTICS_YANDEX_ENABLED = env_bool("ANALYTICS_YANDEX_ENABLED", False)
    ANALYTICS_YANDEX_COUNTER_ID = os.getenv("ANALYTICS_YANDEX_COUNTER_ID", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,11}", ANALYTICS_YANDEX_COUNTER_ID):
        ANALYTICS_YANDEX_COUNTER_ID = ""

    SESSION_COOKIE_HTTPONLY = True
    # Secure-cookie нельзя включать неявно для существующих HTTP-развёртываний:
    # браузер не вернёт такую session cookie по HTTP, и Flask-WTF потеряет
    # серверную часть CSRF-токена между GET формы и POST. Для production HTTPS
    # SESSION_COOKIE_SECURE=True явно задаётся в .env/default.env.
    SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
    PERMANENT_SESSION_LIFETIME_SECONDS = int(
        os.getenv("PERMANENT_SESSION_LIFETIME_SECONDS", "28800")
    )
    # Flask-WTF передаёт это значение в itsdangerous как max_age,
    # поэтому здесь обязательно число секунд, а не datetime.timedelta.
    WTF_CSRF_TIME_LIMIT_SECONDS = int(os.getenv("WTF_CSRF_TIME_LIMIT_SECONDS", "7200"))
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", str(8 * 1024 * 1024)))

    LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "8"))
    LOGIN_BLOCK_SECONDS = int(os.getenv("LOGIN_BLOCK_SECONDS", "900"))

    # PostgreSQL
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_NAME = os.getenv("DB_NAME", "vrn_history")
    DB_USER = os.getenv("DB_USER", "postgres")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "postgres")

    def database_url(self, async_mode: bool = False) -> str:
        driver = "postgresql+asyncpg" if async_mode else "postgresql"
        return (
            f"{driver}://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )

    # Redis
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    CACHE_TYPE = os.getenv("CACHE_TYPE", "RedisCache")
    CACHE_KEY_PREFIX = os.getenv("CACHE_KEY_PREFIX", "vrn-history:")
    CONTENT_CACHE_ENABLED = env_bool("CONTENT_CACHE_ENABLED", True)
    CONTENT_CACHE_TIMEOUT = max(1, int(os.getenv("CONTENT_CACHE_TIMEOUT", "300")))
    CACHE_SOCKET_TIMEOUT = float(os.getenv("CACHE_SOCKET_TIMEOUT", "0.5"))
    redis = Redis.from_url(
        REDIS_URL,
        socket_connect_timeout=CACHE_SOCKET_TIMEOUT,
        socket_timeout=CACHE_SOCKET_TIMEOUT,
    )

    # Optional uploaded narration; disabled until owner operational acceptance.
    ARTICLE_AUDIO_ENABLED = env_bool("ARTICLE_AUDIO_ENABLED", False)
    ARTICLE_AUDIO_LIBRARY_BYTES = int(os.getenv("ARTICLE_AUDIO_LIBRARY_BYTES", str(256 * 1024 * 1024)))
    ARTICLE_AUDIO_FFMPEG = os.getenv("ARTICLE_AUDIO_FFMPEG", "ffmpeg")

    # Медиа. Относительные пути из .env всегда считаются от корня проекта,
    # чтобы gunicorn/systemd/Celery не писали файлы в разные cwd.
    UPLOAD_FOLDER = project_path(
        os.getenv("UPLOAD_FOLDER", os.path.join("static", "uploads", "previews")),
        BASE_DIR,
    )
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
    AVATARS_FOLDER = project_path(
        os.getenv("AVATARS_FOLDER", os.path.join("static", "uploads", "us_avatars")),
        BASE_DIR,
    )
    AVATARS_URL = "/static/uploads/us_avatars/"

    # Совместимость со старым кодом
    FULL_AVATARS_PATH = AVATARS_FOLDER
    AVATAR_DIR = AVATARS_URL

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_FILE = os.getenv("LOG_FILE", os.path.join(BASE_DIR, "logs", "app.log"))

    @classmethod
    def allowed_file(cls, filename: str) -> bool:
        return (
            "." in filename
            and filename.rsplit(".", 1)[1].lower() in cls.ALLOWED_EXTENSIONS
        )

    @classmethod
    def validate(cls) -> None:
        if not 6 * 1024 * 1024 <= cls.ARTICLE_AUDIO_LIBRARY_BYTES <= 2 * 1024 * 1024 * 1024:
            raise RuntimeError("ARTICLE_AUDIO_LIBRARY_BYTES должен быть от 6 МиБ до 2 ГиБ")
        unsafe_keys = {
            None,
            "",
            "fallback-secret-key-for-development",
            "development-only-secret-key-change-me",
            "replace-with-a-random-secret-of-at-least-32-characters",
        }
        if not cls.DEBUG and (
            cls.SECRET_KEY in unsafe_keys or len(cls.SECRET_KEY or "") < 32
        ):
            raise RuntimeError(
                "В production необходимо задать SECRET_KEY длиной не менее 32 символов"
            )

        public_url = urlsplit(cls.PUBLIC_BASE_URL)
        if (
            public_url.scheme not in {"http", "https"}
            or not public_url.hostname
            or public_url.path not in {"", "/"}
            or public_url.query
            or public_url.fragment
        ):
            raise RuntimeError(
                "PUBLIC_BASE_URL должен быть origin без пути, например "
                "https://genealogiya-i-cerkov.ru"
            )
        if not cls.DEBUG and public_url.scheme != "https":
            raise RuntimeError("В production PUBLIC_BASE_URL должен использовать HTTPS")

        if cls.INDEXNOW_KEY and not re.fullmatch(
            r"[A-Za-z0-9-]{8,128}", cls.INDEXNOW_KEY
        ):
            raise RuntimeError(
                "INDEXNOW_KEY должен содержать 8–128 символов A-Z, a-z, 0-9 или '-'"
            )


config = Config()
cache = Cache()
csrf = CSRFProtect()
