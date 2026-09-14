"""Canonical HistoricalEntity relation helpers."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from components.models.article import Article
from components.models.historical_relation import HistoricalRelation, HistoricalRelationEvidence
from components.models.research import ArticleProfile, RELATION_TYPES


RELATION_LABELS = {
    "served_at": ("Служил в", "Здесь служил"),
    "associated_with": ("Связан с", "Связан с"),
    "relative": ("Родственник", "Родственник"),
    "mentioned_with": ("Упоминается вместе", "Упоминается вместе"),
    "dedicated_to": ("Посвящён", "Посвящено этой сущности"),
    "located_in": ("Находится в", "Здесь находится"),
}


@dataclass(frozen=True)
class PublicRelation:
    relation: HistoricalRelation
    other_entity: object
    direction: str
    label: str


def relation_label(relation_type: str, direction: str = "outgoing") -> str:
    labels = RELATION_LABELS.get(relation_type, (relation_type, relation_type))
    return labels[0] if direction == "outgoing" else labels[1]


def _get_or_create_relation(db_session, source_entity_id: int, target_entity_id: int, relation_type: str):
    if relation_type not in RELATION_TYPES:
        raise ValueError("Неизвестный тип исторической связи.")
    if source_entity_id == target_entity_id:
        raise ValueError("Историческая сущность не может быть связана сама с собой.")

    relation = db_session.query(HistoricalRelation).filter(
        HistoricalRelation.source_entity_id == source_entity_id,
        HistoricalRelation.target_entity_id == target_entity_id,
        HistoricalRelation.relation_type == relation_type,
    ).one_or_none()
    if relation is None:
        relation = HistoricalRelation(
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            relation_type=relation_type,
        )
        db_session.add(relation)
        db_session.flush()
    return relation


def add_relation_evidence(
    db_session,
    *,
    source_entity_id: int,
    target_entity_id: int,
    relation_type: str,
    origin_article_id: int | None,
    note: str | None = None,
    evidence_text: str | None = None,
):
    relation = _get_or_create_relation(
        db_session,
        source_entity_id,
        target_entity_id,
        relation_type,
    )
    evidence = db_session.query(HistoricalRelationEvidence).filter(
        HistoricalRelationEvidence.relation_id == relation.id,
        HistoricalRelationEvidence.origin_article_id == origin_article_id,
    ).one_or_none()
    if evidence is None:
        evidence = HistoricalRelationEvidence(
            relation_id=relation.id,
            origin_article_id=origin_article_id,
        )
        db_session.add(evidence)
    evidence.note = (note or "").strip() or None
    evidence.evidence_text = (evidence_text or "").strip() or None
    db_session.flush()
    return relation, evidence


def sync_article_entity_relations(db_session, article: Article) -> int:
    """Project legacy article relations into canonical entity relations.

    The article form remains backwards compatible. Each save replaces only the
    evidence owned by that publication, while the canonical edge survives when
    another publication still supports it.
    """
    previous_evidence = (
        db_session.query(HistoricalRelationEvidence)
        .filter(HistoricalRelationEvidence.origin_article_id == article.id)
        .all()
    )
    old_relation_ids = {row.relation_id for row in previous_evidence}
    # Delete ORM instances rather than a bulk DELETE. Otherwise SQLite can reuse
    # the primary key while the removed object is still present in identity_map,
    # producing a stale-identity SAWarning on the replacement evidence row.
    for row in previous_evidence:
        db_session.delete(row)
    if previous_evidence:
        db_session.flush()

    source_entity_id = article.profile.entity_id if article.profile is not None else None
    created = 0
    if source_entity_id:
        target_article_ids = {
            relation.related_article_id for relation in article.outgoing_relations
        }
        target_entities = {}
        if target_article_ids:
            target_entities = dict(
                db_session.query(ArticleProfile.article_id, ArticleProfile.entity_id)
                .filter(
                    ArticleProfile.article_id.in_(target_article_ids),
                    ArticleProfile.entity_id.is_not(None),
                )
                .all()
            )

        for legacy in article.outgoing_relations:
            target_entity_id = target_entities.get(legacy.related_article_id)
            if not target_entity_id or target_entity_id == source_entity_id:
                continue
            relation, _ = add_relation_evidence(
                db_session,
                source_entity_id=source_entity_id,
                target_entity_id=target_entity_id,
                relation_type=legacy.relation_type,
                origin_article_id=article.id,
                note=legacy.note,
            )
            old_relation_ids.discard(relation.id)
            created += 1

    # Remove only graph edges that lost their last piece of evidence. This keeps
    # a canonical relation alive when another publication independently supports it.
    for relation_id in old_relation_ids:
        has_evidence = db_session.query(HistoricalRelationEvidence.id).filter(
            HistoricalRelationEvidence.relation_id == relation_id
        ).first()
        if not has_evidence:
            relation = db_session.get(HistoricalRelation, relation_id)
            if relation is not None:
                db_session.delete(relation)
    db_session.flush()
    return created


def backfill_historical_relations(db_session, *, after_article_id: int = 0, limit: int | None = None) -> tuple[int, int]:
    """Backfill legacy ArticleRelation rows without loading the whole corpus."""
    query = db_session.query(Article).filter(
        Article.id > after_article_id,
        Article.status != "deleted",
    ).order_by(Article.id.asc())
    if limit is not None:
        query = query.limit(max(0, int(limit)))
    articles = query.all()
    relations = 0
    for article in articles:
        relations += sync_article_entity_relations(db_session, article)
    return len(articles), relations


def public_entity_relations(db_session, entity_id: int) -> tuple[PublicRelation, ...]:
    """Return graph edges only when the opposite entity has public material."""
    public_entity_ids = {
        value
        for (value,) in db_session.query(ArticleProfile.entity_id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(
            ArticleProfile.entity_id.is_not(None),
            Article.status == "published",
        )
        .distinct()
        .all()
    }
    rows = (
        db_session.query(HistoricalRelation)
        .options(
            joinedload(HistoricalRelation.source_entity),
            joinedload(HistoricalRelation.target_entity),
            joinedload(HistoricalRelation.evidence).joinedload(HistoricalRelationEvidence.origin_article),
        )
        .filter(
            or_(
                HistoricalRelation.source_entity_id == entity_id,
                HistoricalRelation.target_entity_id == entity_id,
            )
        )
        .order_by(HistoricalRelation.relation_type.asc(), HistoricalRelation.id.asc())
        .all()
    )

    result = []
    for relation in rows:
        if relation.source_entity_id == entity_id:
            other = relation.target_entity
            direction = "outgoing"
        else:
            other = relation.source_entity
            direction = "incoming"
        if other is None or other.id not in public_entity_ids:
            continue
        result.append(PublicRelation(
            relation=relation,
            other_entity=other,
            direction=direction,
            label=relation_label(relation.relation_type, direction),
        ))
    return tuple(result)
