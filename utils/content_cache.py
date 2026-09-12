"""Cache validated schemas, with the database owning the active generation."""
import hashlib
import logging
from typing import Callable, TypeVar

from flask import current_app, has_app_context
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from components.models.cache_version import (
    CACHE_TOKEN_FLAG,
    ContentCacheVersion,
    DIRTY_FLAG,
)
from setting import config


logger = logging.getLogger(__name__)
CACHE_FORMAT_VERSION = "v2"
SchemaT = TypeVar("SchemaT", bound=BaseModel)
redis_client = config.redis


def make_content_cache_key(token: str, key: str) -> str:
    prefix = current_app.config.get("CACHE_KEY_PREFIX", config.CACHE_KEY_PREFIX)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"{prefix}public-data:{CACHE_FORMAT_VERSION}:{token}:{digest}"


def get_cached_schema(
    db_session,
    key: str,
    schema_type: type[SchemaT],
    loader: Callable[[], SchemaT | None],
    timeout: int | None = None,
) -> SchemaT | None:
    """Return a detached schema and never expose ORM instances to the cache."""
    # Never put a request's pending changes or a session-specific response in Redis.
    if (
        not has_app_context()
        or not current_app.config.get("CONTENT_CACHE_ENABLED", True)
        or db_session.info.get(DIRTY_FLAG)
        or db_session.new or db_session.dirty or db_session.deleted
    ):
        return loader()

    token = db_session.info.get(CACHE_TOKEN_FLAG)
    if token is None:
        token = db_session.execute(
            select(ContentCacheVersion.token).where(
                ContentCacheVersion.scope == "public"
            )
        ).scalar_one_or_none()
        if token is not None:
            db_session.info[CACHE_TOKEN_FLAG] = token
    if token is None:
        return loader()

    cache_key = make_content_cache_key(token, key)
    try:
        hit = redis_client.get(cache_key)
        if hit is not None:
            return schema_type.model_validate_json(hit)
    except ValidationError:
        logger.warning("Некорректные данные удалены из кэша: %s", key)
        try:
            redis_client.delete(cache_key)
        except Exception:
            pass
    except Exception:
        logger.warning("Кэш недоступен; публичные данные будут прочитаны из БД")
        return loader()

    data = loader()
    if data is None:
        return None
    if not isinstance(data, schema_type):
        data = schema_type.model_validate(data)
    try:
        redis_client.set(
            cache_key,
            data.model_dump_json(),
            ex=timeout or current_app.config.get("CONTENT_CACHE_TIMEOUT", 300),
        )
    except Exception:
        logger.warning("Не удалось записать публичные данные в кэш")
    # A concurrent commit selects a different token. This late write can only
    # populate the old generation, which expires naturally and is never reused.
    return data
