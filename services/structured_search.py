"""Structured public search over canonical entities and historical events."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import joinedload

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EVENT_TYPES, EventCitation, HistoricalEvent
from components.models.historical_relation import HistoricalRelation, HistoricalRelationEvidence
from components.models.research import ArticleProfile
from services.historical_relations import relation_label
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
class StructuredSearchRelation:
    relation: HistoricalRelation
    other_entity: HistoricalEntity
    label: str
    evidence: tuple[HistoricalRelationEvidence, ...] = ()


@dataclass(frozen=True)
class StructuredEntitySearchResult:
    entity: HistoricalEntity
    events: tuple[HistoricalEvent, ...] = ()
    relations: tuple[StructuredSearchRelation, ...] = ()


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


def _public_relations_to_place(db_session, entity_ids, place_entity_id):
    """Return only relation proofs that are backed by published material.

    A canonical relation can outlive or aggregate several article-level pieces
    of evidence. Search explanations must not expose a relation when all of its
    surviving evidence belongs to drafts, so the public evidence subset is
    computed explicitly here.
    """
    if place_entity_id is None:
        return {}

    candidate_ids = {int(entity_id) for entity_id in entity_ids if entity_id is not None}
    candidate_ids.discard(place_entity_id)
    if not candidate_ids:
        return {}

    rows = (
        db_session.query(HistoricalRelation)
        .options(
            joinedload(HistoricalRelation.source_entity),
            joinedload(HistoricalRelation.target_entity),
            joinedload(HistoricalRelation.evidence)
            .joinedload(HistoricalRelationEvidence.origin_article)
            .joinedload(Article.category),
        )
        .filter(
            or_(
                and_(
                    HistoricalRelation.source_entity_id.in_(candidate_ids),
                    HistoricalRelation.target_entity_id == place_entity_id,
                ),
                and_(
                    HistoricalRelation.target_entity_id.in_(candidate_ids),
                    HistoricalRelation.source_entity_id == place_entity_id,
                ),
            )
        )
        .order_by(HistoricalRelation.relation_type.asc(), HistoricalRelation.id.asc())
        .all()
    )

    result: dict[int, list[StructuredSearchRelation]] = {}
    for relation in rows:
        public_evidence = tuple(
            proof
            for proof in relation.evidence
            if proof.origin_article is not None and proof.origin_article.status == "published"
        )
        if not public_evidence:
            continue

        if relation.source_entity_id in candidate_ids:
            entity_id = relation.source_entity_id
            other_entity = relation.target_entity
            direction = "outgoing"
        else:
            entity_id = relation.target_entity_id
            other_entity = relation.source_entity
            direction = "incoming"
        if other_entity is None:
            continue

        result.setdefault(entity_id, []).append(
            StructuredSearchRelation(
                relation=relation,
                other_entity=other_entity,
                label=relation_label(relation.relation_type, direction),
                evidence=public_evidence,
            )
        )
    return {entity_id: tuple(items) for entity_id, items in result.items()}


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
    Matching event citations and public relation evidence are eager-loaded so
    the public result can explain why an entity was returned without inventing
    provenance from unrelated article bibliography.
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
    candidates = entity_query.with_entities(
        HistoricalEntity.id, HistoricalEntity.canonical_name
    ).yield_per(200)
    entities = [
        entity for entity in candidates
        if not terms or all(term in normalize_query(entity.canonical_name or "") for term in terms)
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
                joinedload(HistoricalEvent.citations).joinedload(EventCitation.source),
                joinedload(HistoricalEvent.origin_article).joinedload(Article.category),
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

    selected_ids = [entity.id for entity in entities[:limit]]
    by_id = {entity.id: entity for entity in entity_query.filter(
        HistoricalEntity.id.in_(selected_ids)).all()} if selected_ids else {}
    selected_entities = [by_id[entity_id] for entity_id in selected_ids if entity_id in by_id]
    relations_by_entity = _public_relations_to_place(
        db_session,
        (entity.id for entity in selected_entities),
        place_entity_id,
    )
    return [
        StructuredEntitySearchResult(
            entity,
            tuple(events_by_entity.get(entity.id, ())),
            relations_by_entity.get(entity.id, ()),
        )
        for entity in selected_entities
    ]

