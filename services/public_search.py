"""Structured public search helpers for historical entities.

The existing Whoosh index remains responsible for article full-text search.
This module adds a small database-backed layer for stable historical entities so
Search 2.0 can evolve without coupling canonical identities to publication text.
"""
from __future__ import annotations

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.research import ArticleProfile
from utils.search import normalize_query


ENTITY_KIND_LABELS = {
    "person": "Персона",
    "church": "Храм",
    "place": "Место",
}


def _normalized_terms(query: str) -> tuple[str, ...]:
    normalized = normalize_query(query)
    return tuple(term for term in normalized.split() if term)


def _entity_score(entity: HistoricalEntity, raw_query: str, normalized_query: str) -> tuple:
    raw_name = (entity.canonical_name or "").casefold()
    normalized_name = normalize_query(entity.canonical_name or "")

    if raw_name == raw_query:
        rank = 0
    elif normalized_name == normalized_query:
        rank = 1
    elif raw_name.startswith(raw_query):
        rank = 2
    elif normalized_name.startswith(normalized_query):
        rank = 3
    elif raw_query in raw_name:
        rank = 4
    else:
        rank = 5

    return rank, len(raw_name), raw_name, entity.id


def search_public_entities(db_session, query: str, limit: int = 3):
    """Find public person/church/place identities by canonical name.

    Only entities backed by at least one published ArticleProfile are eligible.
    Russian morphology is normalized with the same helper already used by the
    article search, so queries such as ``храмами`` can still match ``храм``.

    Name matching is intentionally performed after the public SQL projection.
    Keeping Unicode/morphology matching in Python avoids database-specific
    case-folding differences (notably SQLite vs PostgreSQL) until Search 2.0
    gets a dedicated normalized-name index.
    """
    if limit <= 0:
        return []

    raw_query = " ".join(str(query or "").split()).casefold()
    normalized_query = normalize_query(query)
    terms = _normalized_terms(query)
    if not raw_query or not normalized_query or not terms:
        return []

    public_entities = (
        db_session.query(HistoricalEntity)
        .join(ArticleProfile, ArticleProfile.entity_id == HistoricalEntity.id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(
            Article.status == "published",
            HistoricalEntity.kind.in_(tuple(ENTITY_KIND_LABELS)),
        )
        .distinct()
        .all()
    )

    entities = []
    for entity in public_entities:
        normalized_name = normalize_query(entity.canonical_name or "")
        if all(term in normalized_name for term in terms):
            entities.append(entity)

    entities.sort(key=lambda entity: _entity_score(entity, raw_query, normalized_query))
    return entities[:limit]
