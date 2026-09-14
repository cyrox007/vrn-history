"""Transaction hook keeping HistoricalRelation in sync with ArticleRelation."""
from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from components.models.article import Article
from components.models.research import ArticleProfile, ArticleRelation


_INSTALLED = False
_INFO_KEY = "historical_relation_article_ids"
_ACTIVE_KEY = "historical_relation_sync_active"


def _changed_article_ids(session: Session) -> set[int]:
    ids = set()

    for obj in session.new:
        if isinstance(obj, ArticleRelation):
            article_id = obj.article_id or getattr(obj.article, "id", None)
            if article_id:
                ids.add(int(article_id))

    for obj in session.dirty:
        if isinstance(obj, Article):
            state = inspect(obj)
            if state.attrs.outgoing_relations.history.has_changes() and obj.id:
                ids.add(int(obj.id))
        elif isinstance(obj, ArticleProfile):
            state = inspect(obj)
            if state.attrs.entity_id.history.has_changes() and obj.article_id:
                ids.add(int(obj.article_id))
        elif isinstance(obj, ArticleRelation):
            article_id = obj.article_id or getattr(obj.article, "id", None)
            if article_id:
                ids.add(int(article_id))

    for obj in session.deleted:
        if isinstance(obj, ArticleRelation) and obj.article_id:
            ids.add(int(obj.article_id))

    return ids


def _sync_before_commit(session: Session):
    if session.info.get(_ACTIVE_KEY):
        return

    article_ids = _changed_article_ids(session)
    article_ids.update(session.info.pop(_INFO_KEY, set()))
    if not article_ids:
        return

    session.info[_ACTIVE_KEY] = True
    try:
        # Materialize article/profile/relation changes first, but keep them in the
        # same transaction. The canonical graph is then written before COMMIT.
        session.flush()
        from services.historical_relations import sync_article_entity_relations

        for article_id in sorted(article_ids):
            article = session.get(Article, article_id)
            if article is not None:
                sync_article_entity_relations(session, article)
        session.flush()
    finally:
        session.info.pop(_ACTIVE_KEY, None)


def install_historical_relation_hooks():
    """Install once per process; all SQLAlchemy Sessions share the contract."""
    global _INSTALLED
    if _INSTALLED:
        return
    event.listen(Session, "before_commit", _sync_before_commit)
    _INSTALLED = True
