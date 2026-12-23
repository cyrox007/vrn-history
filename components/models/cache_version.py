"""Transactionally version public data cached by any web process."""
import logging
from uuid import uuid4

from sqlalchemy import Column, String, event, insert, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from database import Base


logger = logging.getLogger(__name__)


class ContentCacheVersion(Base):
    __tablename__ = "content_cache_versions"

    scope = Column(String(32), primary_key=True)
    token = Column(String(32), nullable=False)


CONTENT_TABLES = {
    "articles", "categories", "tags", "article_tags", "users", "article_profiles",
    "article_sources", "article_relations", "research_sources", "article_citations",
    "historical_entities", "historical_events", "historical_event_participants", "event_citations", "archive_pages", "archive_classifications",
}
DIRTY_FLAG = "public_content_changed"
CACHE_TOKEN_FLAG = "public_cache_token"
CACHE_VERSION_UNAVAILABLE_FLAG = "public_cache_version_unavailable"


@event.listens_for(ContentCacheVersion.__table__, "after_create")
def _seed_version(table, connection, **kwargs):
    connection.execute(insert(table).values(scope="public", token=uuid4().hex))


def _is_missing_version_table_error(exc: DBAPIError) -> bool:
    """Recognize PostgreSQL/SQLite errors caused by an unapplied cache migration."""
    original = getattr(exc, "orig", exc)
    sqlstate = getattr(original, "pgcode", None) or getattr(original, "sqlstate", None)
    if sqlstate == "42P01":  # PostgreSQL undefined_table
        return True

    message = str(original).lower()
    return "content_cache_versions" in message and (
        "does not exist" in message
        or "no such table" in message
        or "undefined table" in message
    )


def _mark_cache_version_unavailable(session, *, dirty: bool = False) -> None:
    session.info[CACHE_VERSION_UNAVAILABLE_FLAG] = True
    session.info.pop(CACHE_TOKEN_FLAG, None)
    if dirty:
        session.info[DIRTY_FLAG] = True


def get_public_cache_version(session) -> str | None:
    """Read the shared generation without breaking the request if migration is pending.

    The SAVEPOINT is important for PostgreSQL: an UndefinedTable error aborts the
    current transaction unless it is isolated and rolled back to a savepoint.
    """
    if session.info.get(CACHE_VERSION_UNAVAILABLE_FLAG):
        return None

    cached = session.info.get(CACHE_TOKEN_FLAG)
    if cached is not None:
        return cached

    connection = session.connection()
    try:
        with connection.begin_nested():
            token = connection.execute(
                select(ContentCacheVersion.token).where(
                    ContentCacheVersion.scope == "public"
                )
            ).scalar_one_or_none()
    except DBAPIError as exc:
        if not _is_missing_version_table_error(exc):
            raise
        _mark_cache_version_unavailable(session)
        logger.warning(
            "Таблица content_cache_versions отсутствует; публичный кэш отключён "
            "для текущего запроса. Выполните `alembic upgrade head`."
        )
        return None

    if token is None:
        _mark_cache_version_unavailable(session)
        logger.warning(
            "В content_cache_versions отсутствует scope=public; публичный кэш "
            "отключён для текущего запроса."
        )
        return None

    session.info[CACHE_TOKEN_FLAG] = token
    return token


def bump_public_cache_version(session):
    """Call in the same transaction as content writes, including SQL imports."""
    if session.info.get(CACHE_VERSION_UNAVAILABLE_FLAG):
        session.info[DIRTY_FLAG] = True
        return

    token = uuid4().hex
    connection = session.connection()
    try:
        with connection.begin_nested():
            result = connection.execute(
                update(ContentCacheVersion.__table__)
                .where(ContentCacheVersion.scope == "public")
                .values(token=token)
            )
    except DBAPIError as exc:
        if not _is_missing_version_table_error(exc):
            raise
        _mark_cache_version_unavailable(session, dirty=True)
        logger.warning(
            "Таблица content_cache_versions отсутствует; изменение данных будет "
            "сохранено без инвалидации Redis. Выполните `alembic upgrade head`."
        )
        return

    if result.rowcount != 1:
        _mark_cache_version_unavailable(session, dirty=True)
        logger.warning(
            "Не найден scope=public в content_cache_versions; изменение данных "
            "будет сохранено без использования публичного кэша."
        )
        return

    session.info[DIRTY_FLAG] = True
    session.info[CACHE_TOKEN_FLAG] = token


@event.listens_for(Session, "before_flush")
def _version_orm_changes(session, flush_context, instances):
    changed = set(session.new) | set(session.deleted)
    changed.update(
        item for item in session.dirty
        if session.is_modified(item, include_collections=True)
    )
    if any(getattr(item, "__tablename__", None) in CONTENT_TABLES for item in changed):
        bump_public_cache_version(session)


@event.listens_for(Session, "do_orm_execute")
def _version_bulk_changes(state):
    if state.is_insert or state.is_update or state.is_delete:
        table = getattr(state.statement, "table", None)
        if getattr(table, "name", None) in CONTENT_TABLES:
            bump_public_cache_version(state.session)


@event.listens_for(Session, "after_transaction_end")
def _clear_transaction_state(session, transaction):
    if transaction.parent is None:
        session.info.pop(DIRTY_FLAG, None)
        session.info.pop(CACHE_TOKEN_FLAG, None)
        session.info.pop(CACHE_VERSION_UNAVAILABLE_FLAG, None)
