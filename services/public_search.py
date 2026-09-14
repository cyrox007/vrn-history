"""Structured public search helpers for historical entities.

The existing Whoosh index remains responsible for article full-text search.
This module adds a database-backed layer for stable historical entities and
confirmed historical events, without coupling canonical identities to article
text or requiring a second full-text index.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import HistoricalEvent, HistoricalEventParticipant
from components.models.research import ArticleProfile
from utils.search import normalize_query


ENTITY_KIND_LABELS = {
    "person": "Персона",
    "church": "Храм",
    "place": "Место",
}


@dataclass(frozen=True)
class PublicEntitySearchResult:
    entity: HistoricalEntity
    events: tuple[HistoricalEvent, ...] = ()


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


def _public_entities_query(db_session):
    return (
        db_session.query(HistoricalEntity)
        .join(ArticleProfile, ArticleProfile.entity_id == HistoricalEntity.id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(
            Article.status == "published",
            HistoricalEntity.kind.in_(tuple(ENTITY_KIND_LABELS)),
        )
        .distinct()
    )


def _matches_name(entity: HistoricalEntity, terms: tuple[str, ...]) -> bool:
    if not terms:
        return True
    normalized_name = normalize_query(entity.canonical_name or "")
    return all(term in normalized_name for term in terms)


def _event_overlaps(event: HistoricalEvent, year_from: int | None, year_to: int | None) -> bool:
    if year_from is None and year_to is None:
        return True

    start = event.start_year if event.start_year is not None else event.end_year
    end = event.end_year if event.end_year is not None else event.start_year
    if start is None or end is None:
        return False
    if year_from is not None and end < year_from:
        return False
    if year_to is not None and start > year_to:
        return False
    return True


def _public_events_for_entities(db_session, entity_ids):
    if not entity_ids:
        return []

    return (
        db_session.query(HistoricalEvent)
        .outerjoin(Article, Article.id == HistoricalEvent.origin_article_id)
        .outerjoin(
            HistoricalEventParticipant,
            HistoricalEventParticipant.event_id == HistoricalEvent.id,
        )
        .filter(
            or_(
                HistoricalEventParticipant.entity_id.in_(entity_ids),
                HistoricalEvent.place_entity_id.in_(entity_ids),
            ),
            or_(
                HistoricalEvent.origin_article_id.is_(None),
                Article.status == "published",
            ),
        )
        .options(
            joinedload(HistoricalEvent.participants),
            joinedload(HistoricalEvent.place_entity),
        )
        .order_by(HistoricalEvent.start_year, HistoricalEvent.start_month, HistoricalEvent.start_day, HistoricalEvent.id)
        .distinct()
        .all()
    )


def list_public_search_places(db_session):
    """Return public churches/places that can be used as a structured place filter."""
    return (
        _public_entities_query(db_session)
        .filter(HistoricalEntity.kind.in_(("church", "place")))
        .order_by(HistoricalEntity.kind, HistoricalEntity.canonical_name, HistoricalEntity.id)
        .all()
    )


def search_public_entities(db_session, query: str, limit: int = 3):
    """Find public person/church/place identities by canonical name."""
    if limit <= 0:
        return []

    raw_query = " ".join(str(query or "").split()).casefold()
    normalized_query = normalize_query(query)
    terms = _normalized_terms(query)
    if not raw_query or not normalized_query or not terms:
        return []

    entities = [
        entity
        for entity in _public_entities_query(db_session).all()
        if _matches_name(entity, terms)
    ]
    entities.sort(key=lambda entity: _entity_score(entity, raw_query, normalized_query))
    return entities[:limit]


def search_public_entities_filtered(
    db_session,
    query: str = "",
    kind: str | None = None,
    place_entity_id: int | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    limit: int = 100,
):
    """Search public canonical entities using structured historical filters.

    Text is matched against canonical names. Period and place constraints are
    satisfied only by public historical events in which the entity participates
    or is itself the event place. A draft-origin event therefore cannot make a
    public entity appear in filtered search results.
    """
    if limit <= 0:
        return []
    if kind and kind not in ENTITY_KIND_LABELS:
        return []

    raw_query = " ".join(str(query or "").split()).casefold()
    normalized_query = normalize_query(query)
    terms = _normalized_terms(query)

    entity_query = _public_entities_query(db_session)
    if kind:
        entity_query = entity_query.filter(HistoricalEntity.kind == kind)

    entities = [entity for entity in entity_query.all() if _matches_name(entity, terms)]
    if not entities:
        return []

    requires_event_match = place_entity_id is not None or year_from is not None or year_to is not None
    if not requires_event_match:
        if terms:
            entities.sort(key=lambda entity: _entity_score(entity, raw_query, normalized_query))
        else:
            entities.sort(key=lambda entity: ((entity.canonical_name or "").casefold(), entity.id))
        return [PublicEntitySearchResult(entity=entity) for entity in entities[:limit]]

    entity_by_id = {entity.id: entity for entity in entities}
    events_by_entity = {entity.id: [] for entity in entities}
    for event in _public_events_for_entities(db_session, tuple(entity_by_id)):
        if place_entity_id is not None and event.place_entity_id != place_entity_id:
            continue
        if not _event_overlaps(event, year_from, year_to):
            continue

        matched_ids = {
            participant.entity_id
            for participant in event.participants
            if participant.entity_id in entity_by_id
        }
        if event.place_entity_id in entity_by_id:
            matched_ids.add(event.place_entity_id)

        for entity_id in matched_ids:
            events_by_entity[entity_id].append(event)

    matched_entities = [entity for entity in entities if events_by_entity[entity.id]]
    if terms:
        matched_entities.sort(key=lambda entity: _entity_score(entity, raw_query, normalized_query))
    else:
        matched_entities.sort(key=lambda entity: ((entity.canonical_name or "").casefold(), entity.id))

    return [
        PublicEntitySearchResult(entity=entity, events=tuple(events_by_entity[entity.id]))
        for entity in matched_entities[:limit]
    ]
