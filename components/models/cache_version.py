"""Transactionally version public data cached by any web process."""
from uuid import uuid4

from sqlalchemy import Column, String, event, insert, update
from sqlalchemy.orm import Session

from database import Base


class ContentCacheVersion(Base):
    __tablename__ = "content_cache_versions"

    scope = Column(String(32), primary_key=True)
    token = Column(String(32), nullable=False)


CONTENT_TABLES = {"articles", "categories", "tags", "article_tags", "users"}
DIRTY_FLAG = "public_content_changed"
CACHE_TOKEN_FLAG = "public_cache_token"


@event.listens_for(ContentCacheVersion.__table__, "after_create")
def _seed_version(table, connection, **kwargs):
    connection.execute(insert(table).values(scope="public", token=uuid4().hex))


def bump_public_cache_version(session):
    """Call in the same transaction as content writes, including SQL imports."""
    token = uuid4().hex
    session.connection().execute(
        update(ContentCacheVersion.__table__)
        .where(ContentCacheVersion.scope == "public")
        .values(token=token)
    )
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
