"""Structured public search over canonical entities and historical events."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EVENT_TYPES, HistoricalEvent
from components.models.research import ArticleProfile
from services.public_search import ENTITY_KIND_LABELS
from utils.search import normalize_query


EVENT_TYPE_LABELS = {
    "birth": "Рождение",
    "death": "Смерть",
    "ordination": "Рукоположение",
    "appointment": "Назначение",
    "service": "Служение",
    "founded": "Основание",
    "consecrated": "Освящение",
    "closed": "Закрытие",
    "destroyed": "Разрушение",
    "restored": "Восстановление",
    "other": "Другое событие",
}


@dataclass(frozen=True)
class StructuredEntitySearchResult:
    entity: HistoricalEntity
    events: tuple[HistoricalEvent, ...] = ()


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


def _terms(query: str) -> tuple[str, ...]:
    return tuple(term for term in normalize_query(query).split() if term)


def _name_score(entity: HistoricalEntity, query: str) -> tuple:
    raw_query = " ".join(str(query or "").split()).casefold()
    normalized_query = normalize_query(query)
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
    elif raw_query and raw_query in raw_name:
        rank = 4
    else:
        rank = 5
    return rank, len(raw_name), raw_name, entity.id


def list_public_search_places(db_session):
    return (
        _public_entities_query(db_session)
        .filter(HistoricalEntity.kind.in_(("church", "place")))
        .order_by(HistoricalEntity.kind, HistoricalEntity.canonical_name, HistoricalEntity.id)
        .all()
    )


def structured_search_public_entities(
    db_session,
    *,
    query: str = "",
    kind: str | None = None,
    event_type: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    place_entity_id: int | None = None,
    limit: int = 50,
):
    """Search public entities using canonical identity and confirmed events.

    Period, place and event-type filters are intentionally evaluated against
    ``HistoricalEvent`` rather than article text. This keeps queries such as
    "who served here in the 1890s" tied to editor-confirmed historical facts.
    """
    if limit <= 0 or (kind and kind not in ENTITY_KIND_LABELS):
        return []
    if event_type and event_type not in EVENT_TYPES:
        return []
    if year_from is not None and year_to is not None and year_from > year_to:
        return []

    terms = _terms(query)
    entity_query = _public_entities_query(db_session)
    if kind:
        entity_query = entity_query.filter(HistoricalEntity.kind == kind)
    entities = entity_query.all()

    if terms:
        entities = [
            entity for entity in entities
            if all(term in normalize_query(entity.canonical_name or "") for term in terms)
        ]

    needs_events = event_type is not None or any(
        value is not None for value in (year_from, year_to, place_entity_id)
    )
    events_by_entity: dict[int, list[HistoricalEvent]] = {}
    if needs_events:
        event_query = (
            db_session.query(HistoricalEvent)
            .outerjoin(Article, Article.id == HistoricalEvent.origin_article_id)
            .filter(or_(HistoricalEvent.origin_article_id.is_(None), Article.status == "published"))
            .options(
                joinedload(HistoricalEvent.participants),
                joinedload(HistoricalEvent.place_entity),
            )
        )
        if event_type is not None:
            event_query = event_query.filter(HistoricalEvent.event_type == event_type)
        if place_entity_id is not None:
            event_query = event_query.filter(HistoricalEvent.place_entity_id == place_entity_id)

        event_start = func.coalesce(HistoricalEvent.start_year, HistoricalEvent.end_year)
        event_end = func.coalesce(HistoricalEvent.end_year, HistoricalEvent.start_year)
        if year_from is not None:
            event_query = event_query.filter(event_end >= year_from)
        if year_to is not None:
            event_query = event_query.filter(event_start <= year_to)

        candidate_ids = {entity.id for entity in entities}
        for event in event_query.order_by(HistoricalEvent.start_year, HistoricalEvent.id).all():
            involved_ids = {participant.entity_id for participant in event.participants}
            if event.place_entity_id is not None:
                involved_ids.add(event.place_entity_id)
            for entity_id in involved_ids & candidate_ids:
                events_by_entity.setdefault(entity_id, []).append(event)
        entities = [entity for entity in entities if entity.id in events_by_entity]

    if terms:
        entities.sort(key=lambda entity: _name_score(entity, query))
    else:
        entities.sort(key=lambda entity: ((entity.canonical_name or "").casefold(), entity.id))

    return [
        StructuredEntitySearchResult(entity, tuple(events_by_entity.get(entity.id, ())))
        for entity in entities[:limit]
    ]
