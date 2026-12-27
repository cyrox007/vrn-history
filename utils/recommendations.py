import logging
import os
from threading import Lock

from sqlalchemy.orm import joinedload
from sqlalchemy import select, func
from components.models.associations import article_tags

from components.models.article import Article
from services.recommendation_service import ArticleRecommendationModel, recommendation_model


logger = logging.getLogger(__name__)
_model_lock = Lock()
_model_file_signature = None


def _ensure_model():
    """Return a snapshot of the worker's model; never train or save in Flask."""
    global recommendation_model, _model_file_signature

    with _model_lock:
        try:
            stat = os.stat(recommendation_model.model_path)
        except FileNotFoundError:
            _model_file_signature = None
            return None
        except OSError:
            _model_file_signature = None
            logger.exception("Не удалось проверить файл модели рекомендаций")
            return None

        # Celery atomically replaces the file. Include the inode as well as
        # timestamps so a replacement with an identical mtime is noticed too.
        signature = (
            stat.st_dev, stat.st_ino, stat.st_size,
            stat.st_mtime_ns, stat.st_ctime_ns,
        )
        if signature != _model_file_signature:
            candidate = ArticleRecommendationModel(recommendation_model.model_path)
            candidate.load()
            # Remember failed versions too: a corrupt file should not be
            # deserialized on every request. A new version triggers another try.
            _model_file_signature = signature
            recommendation_model = candidate

        # Swap whole instances, so concurrent requests keep a consistent matrix
        # and article ID list while a newer snapshot is being loaded.
        return recommendation_model if recommendation_model.is_trained else None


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


def _tag_ranked_articles(db_session, article, limit):
    """Bounded live editorial candidates, independent of model availability."""
    shared = article_tags.alias("shared")
    source_tags = select(article_tags.c.tag_id).where(article_tags.c.article_id == article.id)
    ranked_ids = db_session.scalars(
        select(shared.c.article_id)
        .join(Article, Article.id == shared.c.article_id)
        .where(
            shared.c.tag_id.in_(source_tags),
            Article.status == "published",
            Article.category_id.isnot(None),
            Article.id != article.id,
        )
        .group_by(shared.c.article_id, Article.updated_at)
        .order_by(
            func.count(func.distinct(shared.c.tag_id)).desc(),
            Article.updated_at.desc(),
            shared.c.article_id.desc(),
        )
        .limit(limit)
    ).all()
    return _load_ranked_articles(db_session, article.id, ranked_ids)


def _combined_rank(model_rows, tag_rows, limit):
    """Reciprocal rank fusion of independent editorial and textual signals.

    A result supported by both sources receives both contributions. Equal
    single-source ranks favor explicit editorial relevance; candidates
    supported by only one source keep its order. No unbounded candidate fetch or
    cross-source comparison of incompatible raw scores is needed.
    """
    model_ranks = {row.id: rank for rank, row in enumerate(model_rows, 1)}
    tag_ranks = {row.id: rank for rank, row in enumerate(tag_rows, 1)}
    rows = {row.id: row for row in model_rows + tag_rows}

    def sort_key(row):
        model_rank = model_ranks.get(row.id)
        tag_rank = tag_ranks.get(row.id)
        score = sum(1 / (5 + rank) for rank in (model_rank, tag_rank) if rank is not None)
        return (-score, tag_rank is None, tag_rank or 0, model_rank or 0, row.id)

    return sorted(rows.values(), key=sort_key)[:limit]


def _fallback_recommendations(db_session, article, excluded_ids, limit):
    """Fill unused slots from the same category, then other publications."""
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
    remaining = limit
    if article.category_id is not None and remaining > 0:
        recommendations.extend(
            base_query.filter(Article.category_id == article.category_id)
            .order_by(Article.updated_at.desc(), Article.created_at.desc(), Article.id.desc())
            .limit(remaining)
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

    candidate_limit = top_n * 3
    model_rows = []
    try:
        model = _ensure_model()
        if model is not None:
            similar_ids = model.get_similar_articles(
                article_id,
                top_n=candidate_limit,
            )
            model_rows = _load_ranked_articles(db_session, article_id, similar_ids[:candidate_limit])
    except Exception:
        logger.exception(
            "Не удалось получить модельные рекомендации для статьи %s",
            article_id,
        )

    tag_rows = _tag_ranked_articles(db_session, article, candidate_limit)
    ranked = _combined_rank(model_rows, tag_rows, top_n)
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
