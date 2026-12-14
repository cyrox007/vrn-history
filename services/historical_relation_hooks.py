"""Transaction hook keeping HistoricalRelation in sync with ArticleRelation."""
from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from components.models.article import Article
from components.models.research import ArticleProfile, ArticleRelation


_INSTALLED = False
_INFO_KEY = "historical_relation_article_ids"
_ACTIVE_KEY = "historical_relation_sync_active"


def _remember_after_flush(session: Session, flush_context):
    """Keep changes from every flush until the enclosing transaction commits."""
    if session.info.get(_ACTIVE_KEY):
        return
    article_ids = session.info.setdefault(_INFO_KEY, set())
    target_ids = session.info.setdefault(_INFO_KEY + "_targets", set())
    for obj in session.new.union(session.dirty).union(session.deleted):
        state = inspect(obj)
        if isinstance(obj, Article):
            if obj.id and state.attrs.outgoing_relations.history.has_changes():
                article_ids.add(obj.id)
            if obj.id and (obj in session.deleted or state.attrs.profile.history.has_changes()):
                target_ids.add(obj.id)
        elif isinstance(obj, ArticleProfile):
            if obj.article_id and (
                obj in session.new or obj in session.deleted
                or state.attrs.entity_id.history.has_changes()
                or state.attrs.entity.history.has_changes()
            ):
                if obj not in session.new:
                    article_ids.add(obj.article_id)
                target_ids.add(obj.article_id)
        elif isinstance(obj, ArticleRelation):
            if obj.article_id:
                article_ids.add(obj.article_id)
            article_ids.update(
                value for value in state.attrs.article_id.history.deleted if value
            )


def _sync_before_commit(session: Session):
    if session.info.get(_ACTIVE_KEY) or session.in_nested_transaction():
        return
    session.flush()
    article_ids = session.info.pop(_INFO_KEY, set())
    target_ids = session.info.pop(_INFO_KEY + "_targets", set())
    if target_ids:
        article_ids.update(
            article_id for (article_id,) in session.query(ArticleRelation.article_id)
            .filter(ArticleRelation.related_article_id.in_(target_ids)).distinct()
        )
    if not article_ids:
        return

    session.info[_ACTIVE_KEY] = True
    try:
        from services.historical_relations import sync_article_entity_relations

        for article_id in sorted(article_ids):
            article = session.get(Article, article_id)
            if article is not None:
                sync_article_entity_relations(session, article)
        session.flush()
    finally:
        session.info.pop(_ACTIVE_KEY, None)


def _clear_after_transaction(session: Session, transaction):
    if transaction.parent is None:
        session.info.pop(_INFO_KEY, None)
        session.info.pop(_INFO_KEY + "_targets", None)


def install_historical_relation_hooks():
    """Install once per process; all SQLAlchemy Sessions share the contract."""
    global _INSTALLED
    if _INSTALLED:
        return
    event.listen(Session, "after_flush", _remember_after_flush)
    event.listen(Session, "before_commit", _sync_before_commit)
    event.listen(Session, "after_transaction_end", _clear_after_transaction)
    _INSTALLED = True

