import logging
from threading import Lock

from sqlalchemy.orm import joinedload

from components.models.article import Article
from services.recommendation_service import recommendation_model


logger = logging.getLogger(__name__)
_model_lock = Lock()


def _ensure_model(db_session, article_id):
    """Load the model or rebuild it from the current published corpus."""
    with _model_lock:
        if not recommendation_model.is_trained:
            recommendation_model.load()

        model_is_stale = (
            not recommendation_model.is_trained
            or article_id not in recommendation_model.article_ids
            or recommendation_model.needs_retraining()
        )
        if not model_is_stale:
            return True

        articles = (
            db_session.query(Article)
            .filter(Article.status == "published")
            .order_by(Article.id)
            .all()
        )
        if not recommendation_model.fit(articles):
            return False

        try:
            recommendation_model.save()
        except Exception:
            # The in-memory model is still usable for the current request.
            logger.exception("Не удалось сохранить обновлённую модель рекомендаций")
        return True


def _load_ranked_articles(db_session, article_id, article_ids):
    """Return only valid public articles while retaining model score order."""
    if not article_ids:
        return []

    unique_ids = list(dict.fromkeys(article_ids))
    rows = (
        db_session.query(Article)
        .options(joinedload(Article.category))
        .filter(
            Article.id.in_(unique_ids),
            Article.id != article_id,
            Article.status == "published",
            Article.category_id.isnot(None),
        )
        .all()
    )
    by_id = {article.id: article for article in rows}
    return [by_id[item_id] for item_id in unique_ids if item_id in by_id]


def _fallback_recommendations(db_session, article, excluded_ids, limit):
    """Prefer recent articles from the same category, then other publications."""
    if limit <= 0:
        return []

    excluded = set(excluded_ids)
    excluded.add(article.id)
    base_query = (
        db_session.query(Article)
        .options(joinedload(Article.category))
        .filter(
            Article.status == "published",
            Article.category_id.isnot(None),
            Article.id.notin_(excluded),
        )
    )

    recommendations = []
    if article.category_id is not None:
        recommendations = (
            base_query.filter(Article.category_id == article.category_id)
            .order_by(Article.updated_at.desc(), Article.created_at.desc(), Article.id.desc())
            .limit(limit)
            .all()
        )

    remaining = limit - len(recommendations)
    if remaining > 0:
        selected_ids = excluded | {item.id for item in recommendations}
        recommendations.extend(
            db_session.query(Article)
            .options(joinedload(Article.category))
            .filter(
                Article.status == "published",
                Article.category_id.isnot(None),
                Article.id.notin_(selected_ids),
            )
            .order_by(Article.updated_at.desc(), Article.created_at.desc(), Article.id.desc())
            .limit(remaining)
            .all()
        )

    return recommendations


def get_article_recommendations(db_session, article_id, top_n=5):
    """Return public, canonical and deterministically ordered recommendations."""
    top_n = max(0, min(int(top_n), 20))
    if top_n == 0:
        return []

    article = (
        db_session.query(Article)
        .filter(Article.id == article_id, Article.status == "published")
        .first()
    )
    if article is None:
        return []

    ranked = []
    try:
        if _ensure_model(db_session, article_id):
            similar_ids = recommendation_model.get_similar_articles(
                article_id,
                top_n=max(top_n * 3, top_n),
            )
            ranked = _load_ranked_articles(db_session, article_id, similar_ids)[:top_n]
    except Exception:
        logger.exception(
            "Не удалось получить модельные рекомендации для статьи %s",
            article_id,
        )

    if len(ranked) < top_n:
        ranked.extend(
            _fallback_recommendations(
                db_session,
                article,
                excluded_ids=[item.id for item in ranked],
                limit=top_n - len(ranked),
            )
        )

    return ranked[:top_n]
