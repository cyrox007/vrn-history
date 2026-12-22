"""Conservative relation extraction for already-known historical entities."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import ResearchSuggestion
from components.models.research import ArticleProfile, ArticleRelation
from services.historical_relations import add_relation_evidence
from services.research_extraction import EXTRACTOR_VERSION, content_hash, html_to_text
from utils.search import normalize_text


_RELATION_PATTERNS = (
    ("relative", re.compile(r"\b(?:сын|дочь|брат|сестра|отец|мать|супруг|супруга|муж|жена|родственник|родственница)\b", re.IGNORECASE), 93),
    ("served_at", re.compile(r"\b(?:служил(?:а)?|настоятель(?:ем|ьницей)?|священник(?:ом)?|диакон(?:ом)?|назначен(?:а)?\s+(?:настоятел|священ))\b", re.IGNORECASE), 90),
    ("located_in", re.compile(r"\b(?:находится|находился|расположен(?:а)?|располагался|располагалась)\b", re.IGNORECASE), 91),
    ("dedicated_to", re.compile(r"\b(?:посвящ[её]н(?:а)?|во\s+имя|в\s+честь)\b", re.IGNORECASE), 88),
    ("associated_with", re.compile(r"\b(?:связан(?:а)?\s+с|связано\s+с|тесно\s+связан)\b", re.IGNORECASE), 82),
)


def _sentences(text: str):
    for match in re.finditer(r"[^.!?;]+(?:[.!?;]+|$)", text):
        sentence = match.group(0).strip()
        if sentence:
            yield sentence


def _aliases(value: str | None):
    if not value:
        return ()
    return tuple(
        part.strip()
        for part in re.split(r"[,;\n]+", value)
        if len(part.strip()) >= 4
    )


def _entity_alias_index(db_session, source_entity_id: int):
    entities = {
        entity.id: entity
        for entity in db_session.query(HistoricalEntity).filter(
            HistoricalEntity.id != source_entity_id
        ).all()
    }
    alias_map = {entity_id: {entity.canonical_name} for entity_id, entity in entities.items()}
    if entities:
        for entity_id, alternate_names in db_session.query(
            ArticleProfile.entity_id,
            ArticleProfile.alternate_names,
        ).filter(
            ArticleProfile.entity_id.in_(entities),
            ArticleProfile.alternate_names.is_not(None),
        ).all():
            alias_map[entity_id].update(_aliases(alternate_names))
    return [
        (entity, tuple(sorted({alias for alias in alias_map[entity_id] if len(alias) >= 4}, key=len, reverse=True)))
        for entity_id, entity in entities.items()
    ]


def _allowed_relation(source_kind: str, target_kind: str, relation_type: str) -> bool:
    if relation_type == "served_at":
        return source_kind == "person" and target_kind == "church"
    if relation_type == "relative":
        return source_kind == "person" and target_kind == "person"
    if relation_type == "located_in":
        return source_kind == "church" and target_kind == "place"
    if relation_type == "dedicated_to":
        return source_kind == "church" and target_kind == "person"
    return relation_type == "associated_with"


def _fingerprint(relation_type: str, target_entity_id: int, evidence_text: str) -> str:
    stable = json.dumps(
        {
            "type": "relation",
            "relation_type": relation_type,
            "target_entity_id": int(target_entity_id),
            "evidence": re.sub(r"\s+", " ", evidence_text).strip().casefold(),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def _match_alias(sentence_folded: str, sentence_normalized: str, aliases: tuple[str, ...]):
    """Return an alias mentioned literally or in an inflected Russian form."""
    for alias in aliases:
        if alias.casefold() in sentence_folded:
            return alias
        normalized_alias = normalize_text(alias)
        if normalized_alias and normalized_alias in sentence_normalized:
            return alias
    return None


def extract_relation_suggestions(db_session, article: Article, html: str | None = None) -> list[dict]:
    """Find explicit relation phrases that mention an already-known entity."""
    if article.profile is None or article.profile.entity is None:
        return []
    source_entity = article.profile.entity
    text = html_to_text(article.content if html is None else html)
    if not text:
        return []

    targets = _entity_alias_index(db_session, source_entity.id)
    result = []
    seen = set()
    for sentence in _sentences(text):
        folded = sentence.casefold()
        normalized_sentence = normalize_text(sentence)
        for target, aliases in targets:
            matched_alias = _match_alias(folded, normalized_sentence, aliases)
            if not matched_alias:
                continue
            for relation_type, pattern, confidence in _RELATION_PATTERNS:
                if not _allowed_relation(source_entity.kind, target.kind, relation_type):
                    continue
                if not pattern.search(sentence):
                    continue
                fingerprint = _fingerprint(relation_type, target.id, sentence)
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                result.append({
                    "suggestion_type": "relation",
                    "target_key": relation_type,
                    "payload": {
                        "relation_type": relation_type,
                        "target_entity_id": target.id,
                        "target_name": target.canonical_name,
                        "target_kind": target.kind,
                        "matched_alias": matched_alias,
                    },
                    "evidence_text": sentence,
                    "confidence": confidence,
                    "fingerprint": fingerprint,
                })
    return sorted(result, key=lambda row: (-row["confidence"], row["payload"]["target_name"].casefold()))


def persist_relation_suggestions(db_session, article: Article) -> list[ResearchSuggestion]:
    current_hash = content_hash(article.content)
    candidates = extract_relation_suggestions(db_session, article)
    db_session.query(ResearchSuggestion).filter(
        ResearchSuggestion.article_id == article.id,
        ResearchSuggestion.suggestion_type == "relation",
        ResearchSuggestion.status == "pending",
        ResearchSuggestion.content_hash != current_hash,
    ).update({ResearchSuggestion.status: "stale"}, synchronize_session=False)

    stored = []
    for candidate in candidates:
        row = db_session.query(ResearchSuggestion).filter(
            ResearchSuggestion.article_id == article.id,
            ResearchSuggestion.fingerprint == candidate["fingerprint"],
        ).one_or_none()
        if row is None:
            row = ResearchSuggestion(
                article_id=article.id,
                suggestion_type="relation",
                target_key=candidate["target_key"],
                payload_json=json.dumps(candidate["payload"], ensure_ascii=False, sort_keys=True),
                evidence_text=candidate["evidence_text"],
                confidence=candidate["confidence"],
                fingerprint=candidate["fingerprint"],
                extractor_version=EXTRACTOR_VERSION,
                content_hash=current_hash,
                status="pending",
            )
            db_session.add(row)
        elif row.status not in {"rejected", "accepted", "deferred"}:
            row.payload_json = json.dumps(candidate["payload"], ensure_ascii=False, sort_keys=True)
            row.evidence_text = candidate["evidence_text"]
            row.confidence = candidate["confidence"]
            row.extractor_version = EXTRACTOR_VERSION
            row.content_hash = current_hash
            if row.status == "stale":
                row.status = "pending"
        stored.append(row)
    db_session.flush()
    return stored


def accept_relation_suggestion(db_session, article: Article, row: ResearchSuggestion, user_id: int | None):
    if row.article_id != article.id or row.suggestion_type != "relation":
        raise ValueError("Это предложение нельзя принять как историческую связь.")
    if article.profile is None or article.profile.entity is None:
        raise ValueError("У статьи нет исторической сущности-источника.")

    payload = json.loads(row.payload_json)
    target = db_session.get(HistoricalEntity, int(payload.get("target_entity_id") or 0))
    if target is None:
        raise ValueError("Связанная историческая сущность больше не существует.")
    relation_type = str(payload.get("relation_type") or "")

    relation, evidence = add_relation_evidence(
        db_session,
        source_entity_id=article.profile.entity.id,
        target_entity_id=target.id,
        relation_type=relation_type,
        origin_article_id=article.id,
        evidence_text=row.evidence_text,
    )

    # Keep the old editor relation visible when the target still has a primary
    # publication. The reviewed textual evidence remains authoritative on its own.
    if target.primary_article_id and target.primary_article_id != article.id:
        legacy = db_session.query(ArticleRelation).filter(
            ArticleRelation.article_id == article.id,
            ArticleRelation.related_article_id == target.primary_article_id,
            ArticleRelation.relation_type == relation_type,
        ).one_or_none()
        if legacy is None:
            article.outgoing_relations.append(ArticleRelation(
                related_article_id=target.primary_article_id,
                relation_type=relation_type,
                note="Подтверждено по тексту статьи",
            ))

    row.status = "accepted"
    row.reviewed_by = user_id
    row.reviewed_at = datetime.utcnow()
    db_session.flush()
    return relation, evidence
