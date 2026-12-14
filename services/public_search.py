"""Structured public search helpers for historical entities.

The existing Whoosh index remains responsible for article full-text search.
This module adds a small database-backed layer for stable historical entities so
Search 2.0 can evolve without coupling canonical identities to publication text.
"""
from __future__ import annotations

from heapq import nsmallest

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


def _entity_score(entity_id, name, normalized_name, raw_query, normalized_query):
    raw_name = (name or "").casefold()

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

    return rank, len(raw_name), raw_name, entity_id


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
        db_session.query(HistoricalEntity.id, HistoricalEntity.canonical_name)
        .join(ArticleProfile, ArticleProfile.entity_id == HistoricalEntity.id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(
            Article.status == "published",
            HistoricalEntity.kind.in_(tuple(ENTITY_KIND_LABELS)),
        )
        .distinct()
        .yield_per(200)
    )

    def matches():
        for entity_id, name in public_entities:
            normalized_name = normalize_query(name or "")
            if all(term in normalized_name for term in terms):
                yield _entity_score(entity_id, name, normalized_name, raw_query, normalized_query)

    ranked = nsmallest(limit, matches())
    ids = [row[-1] for row in ranked]
    if not ids:
        return []
    entities = {entity.id: entity for entity in db_session.query(HistoricalEntity)
                .filter(HistoricalEntity.id.in_(ids)).all()}
    return [entities[entity_id] for entity_id in ids if entity_id in entities]
