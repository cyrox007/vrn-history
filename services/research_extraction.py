"""Deterministic extraction of reviewable historical facts from article text.

The extractor never writes authoritative research data by itself. It emits
candidates with evidence and confidence. Existing articles can be batch-scanned
into ResearchSuggestion rows; an editor then accepts or rejects each candidate.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re

from bs4 import BeautifulSoup

from components.models.article import Article
from components.models.historical_event import (
    EVENT_TYPES,
    HistoricalEvent,
    HistoricalEventParticipant,
    ResearchSuggestion,
)


EXTRACTOR_VERSION = "rules-v1"

_MONTHS = {
    "января": 1, "январь": 1,
    "февраля": 2, "февраль": 2,
    "марта": 3, "март": 3,
    "апреля": 4, "апрель": 4,
    "мая": 5, "май": 5,
    "июня": 6, "июнь": 6,
    "июля": 7, "июль": 7,
    "августа": 8, "август": 8,
    "сентября": 9, "сентябрь": 9,
    "октября": 10, "октябрь": 10,
    "ноября": 11, "ноябрь": 11,
    "декабря": 12, "декабрь": 12,
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_YEAR_PATTERN = r"(?:1[5-9]\d{2}|20\d{2})"
_EXACT_DATE_RE = re.compile(
    rf"(?<!\d)(?P<day>\d{{1,2}})\s+(?P<month>{_MONTH_PATTERN})\s+(?P<year>{_YEAR_PATTERN})(?:\s*г(?:ода|\.)?)?",
    re.IGNORECASE,
)
_MONTH_YEAR_RE = re.compile(
    rf"(?P<month>{_MONTH_PATTERN})\s+(?P<year>{_YEAR_PATTERN})(?:\s*г(?:ода|\.)?)?",
    re.IGNORECASE,
)
_RANGE_RE = re.compile(
    rf"(?<!\d)(?P<start>{_YEAR_PATTERN})\s*(?:[-–—]|по)\s*(?P<end>{_YEAR_PATTERN})(?!\d)",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(rf"(?<!\d)(?P<year>{_YEAR_PATTERN})(?:\s*г(?:ода|\.)?)?(?!\d)", re.IGNORECASE)

_EVENT_PATTERNS = (
    ("birth", "Рождение", re.compile(r"\bродил(?:ся|ась)\b", re.IGNORECASE), 94),
    ("death", "Смерть", re.compile(r"\b(?:умер(?:ла)?|скончал(?:ся|ась)|погиб(?:ла)?)\b", re.IGNORECASE), 94),
    ("ordination", "Рукоположение", re.compile(r"\b(?:рукоположен(?:а)?|хиротонисан(?:а)?|посвящ[её]н(?:а)?\s+в\s+сан)\b", re.IGNORECASE), 90),
    ("appointment", "Назначение", re.compile(r"\b(?:назначен(?:а)?|определ[её]н(?:а)?|избран(?:а)?)\b", re.IGNORECASE), 78),
    ("service", "Служение", re.compile(r"\b(?:служил(?:а)?|настоятель(?:ницей|ем|я)?|благочинн(?:ым|ого|ый))\b", re.IGNORECASE), 76),
    ("founded", "Основание", re.compile(r"\b(?:основан(?:а)?|заложен(?:а)?|построен(?:а)?)\b", re.IGNORECASE), 82),
    ("consecrated", "Освящение", re.compile(r"\bосвящ[её]н(?:а)?\b", re.IGNORECASE), 90),
    ("closed", "Закрытие", re.compile(r"\bзакрыт(?:а)?\b", re.IGNORECASE), 88),
    ("destroyed", "Утрата", re.compile(r"\b(?:разрушен(?:а)?|утрачен(?:а)?|снес[её]н(?:а)?)\b", re.IGNORECASE), 88),
    ("restored", "Восстановление", re.compile(r"\b(?:восстановлен(?:а)?|возвращ[её]н(?:а)?\s+церкв)\b", re.IGNORECASE), 86),
)


def html_to_text(html: str | None) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(str(html), "html.parser")
    for node in soup(["script", "style"]):
        node.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


def content_hash(html: str | None) -> str:
    return hashlib.sha256(html_to_text(html).encode("utf-8")).hexdigest()


def _date_qualifier(sentence: str) -> str:
    lowered = sentence.casefold()
    if re.search(r"\b(?:около|примерно|приблизительно|предположительно)\b", lowered):
        return "circa"
    if re.search(r"\b(?:не\s+позднее|до)\b", lowered):
        return "before"
    if re.search(r"\b(?:не\s+ранее|после)\b", lowered):
        return "after"
    return "exact"


def _extract_date(sentence: str) -> dict | None:
    match = _EXACT_DATE_RE.search(sentence)
    if match:
        return {
            "date_qualifier": _date_qualifier(sentence),
            "start_year": int(match.group("year")),
            "start_month": _MONTHS[match.group("month").casefold()],
            "start_day": int(match.group("day")),
            "end_year": None,
            "end_month": None,
            "end_day": None,
            "date_text": match.group(0),
        }

    match = _RANGE_RE.search(sentence)
    if match:
        start = int(match.group("start"))
        end = int(match.group("end"))
        if end < start:
            return None
        return {
            "date_qualifier": "between",
            "start_year": start,
            "start_month": None,
            "start_day": None,
            "end_year": end,
            "end_month": None,
            "end_day": None,
            "date_text": match.group(0),
        }

    match = _MONTH_YEAR_RE.search(sentence)
    if match:
        return {
            "date_qualifier": _date_qualifier(sentence),
            "start_year": int(match.group("year")),
            "start_month": _MONTHS[match.group("month").casefold()],
            "start_day": None,
            "end_year": None,
            "end_month": None,
            "end_day": None,
            "date_text": match.group(0),
        }

    match = _YEAR_RE.search(sentence)
    if match:
        return {
            "date_qualifier": _date_qualifier(sentence),
            "start_year": int(match.group("year")),
            "start_month": None,
            "start_day": None,
            "end_year": None,
            "end_month": None,
            "end_day": None,
            "date_text": match.group(0),
        }
    return None


def _sentences(text: str):
    for match in re.finditer(r"[^.!?;]+(?:[.!?;]+|$)", text):
        sentence = match.group(0).strip()
        if sentence:
            yield sentence


def _fingerprint(suggestion: dict) -> str:
    stable = {
        "type": suggestion["suggestion_type"],
        "target": suggestion["target_key"],
        "payload": suggestion["payload"],
        "evidence": re.sub(r"\s+", " ", suggestion["evidence_text"]).strip().casefold(),
    }
    raw = json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _event_suggestion(event_type: str, label: str, sentence: str, date_data: dict, confidence: int) -> dict:
    payload = {
        "event_type": event_type,
        "title": label,
        "description": sentence,
        **{key: date_data.get(key) for key in (
            "date_qualifier", "start_year", "start_month", "start_day",
            "end_year", "end_month", "end_day",
        )},
        "date_text": date_data.get("date_text"),
    }
    result = {
        "suggestion_type": "event",
        "target_key": event_type,
        "payload": payload,
        "evidence_text": sentence,
        "confidence": confidence,
    }
    result["fingerprint"] = _fingerprint(result)
    return result


def _profile_suggestions(event: dict, profile_kind: str | None) -> list[dict]:
    event_type = event["target_key"]
    data = event["payload"]
    suggestions = []

    if event_type in {"birth", "death"} and data.get("start_year") and data.get("start_month") and data.get("start_day"):
        field = "birth_date" if event_type == "birth" else "death_date"
        value = f"{data['start_year']:04d}-{data['start_month']:02d}-{data['start_day']:02d}"
        suggestion = {
            "suggestion_type": "profile",
            "target_key": field,
            "payload": {"field": field, "value": value},
            "evidence_text": event["evidence_text"],
            "confidence": min(99, event["confidence"] + (2 if profile_kind == "person" else 0)),
        }
        suggestion["fingerprint"] = _fingerprint(suggestion)
        suggestions.append(suggestion)

    if event_type in {"founded", "closed"} and data.get("start_year"):
        field = "founded_year" if event_type == "founded" else "closed_year"
        suggestion = {
            "suggestion_type": "profile",
            "target_key": field,
            "payload": {"field": field, "value": str(data["start_year"])},
            "evidence_text": event["evidence_text"],
            "confidence": min(99, event["confidence"] + (4 if profile_kind == "temple" else 0)),
        }
        suggestion["fingerprint"] = _fingerprint(suggestion)
        suggestions.append(suggestion)

    return suggestions


def extract_research_suggestions(html: str | None, profile_kind: str | None = None) -> list[dict]:
    """Extract conservative candidates. Partial dates stay partial in event payloads."""
    text = html_to_text(html)
    if not text:
        return []

    result = []
    seen = set()
    for sentence in _sentences(text):
        date_data = _extract_date(sentence)
        if date_data is None:
            continue
        for event_type, label, pattern, base_confidence in _EVENT_PATTERNS:
            if not pattern.search(sentence):
                continue
            confidence = base_confidence
            if profile_kind == "person" and event_type in {"birth", "death", "ordination", "appointment", "service"}:
                confidence = min(99, confidence + 3)
            if profile_kind == "temple" and event_type in {"founded", "consecrated", "closed", "destroyed", "restored"}:
                confidence = min(99, confidence + 4)
            event = _event_suggestion(event_type, label, sentence, date_data, confidence)
            if event["fingerprint"] not in seen:
                seen.add(event["fingerprint"])
                result.append(event)
            for profile in _profile_suggestions(event, profile_kind):
                if profile["fingerprint"] not in seen:
                    seen.add(profile["fingerprint"])
                    result.append(profile)
    return sorted(result, key=lambda row: (-row["confidence"], row["suggestion_type"], row["target_key"]))


def serialize_suggestion(row: ResearchSuggestion) -> dict:
    return {
        "id": row.id,
        "suggestion_type": row.suggestion_type,
        "target_key": row.target_key,
        "payload": json.loads(row.payload_json),
        "evidence_text": row.evidence_text,
        "confidence": row.confidence,
        "fingerprint": row.fingerprint,
        "status": row.status,
        "extractor_version": row.extractor_version,
        "version": row.version,
    }


def review_snapshot(row):
    """Снимок только скалярных данных вопроса, без ORM instrumentation."""
    return {col.key: getattr(row, col.key) for col in ResearchSuggestion.__table__.columns}


def review_outcome(before, row):
    if before is None:
        return "created"
    if before["status"] in {"accepted", "rejected", "stale"} and row.status == "pending":
        return "reopened"
    if before["status"] != "stale" and row.status == "stale":
        return "stale"
    if row.status == "deferred" and before == review_snapshot(row):
        return "deferred"
    return "unchanged" if before == review_snapshot(row) else "updated"


def persist_extracted_suggestions(db_session, article, candidates, kinds, *, dry_run=False, outcomes=None):
    """Общий переход состояний старых извлекателей; план работает на копиях строк."""
    current_hash = content_hash(article.content)
    all_rows = db_session.query(ResearchSuggestion).filter(
        ResearchSuggestion.article_id == article.id,
        ResearchSuggestion.suggestion_type.in_(kinds),
    ).populate_existing().all()
    original = {row.fingerprint: review_snapshot(row) for row in all_rows}
    rows = {row.fingerprint: ResearchSuggestion(**original[row.fingerprint]) if dry_run else row
            for row in all_rows}
    for row in rows.values():
        if row.status == "pending" and row.content_hash != current_hash:
            row.status = "stale"
    stored = []
    for candidate in candidates:
        key = candidate["fingerprint"]
        row = rows.get(key)
        if row is None:
            row = ResearchSuggestion(
                article_id=article.id, suggestion_type=candidate["suggestion_type"],
                target_key=candidate["target_key"], fingerprint=key, status="pending",
            )
            rows[key] = row
            if not dry_run:
                db_session.add(row)
        if row.status not in {"rejected", "accepted", "deferred"}:
            row.payload_json = json.dumps(candidate["payload"], ensure_ascii=False, sort_keys=True)
            row.evidence_text = candidate["evidence_text"]
            row.confidence = candidate["confidence"]
            row.extractor_version = EXTRACTOR_VERSION
            row.content_hash = current_hash
            if row.status == "stale":
                row.status = "pending"
        stored.append(row)
    if outcomes is not None:
        active = {row.fingerprint for row in stored}
        for key, row in rows.items():
            state = review_outcome(original.get(key), row)
            if key in active or state == "stale":
                outcomes[(row.suggestion_type, state)] += 1
            else:
                outcomes[(row.suggestion_type, "deferred" if row.status == "deferred" else "skipped")] += 1
        for row in stored:
            outcomes[(row.suggestion_type, "candidates")] += 1
    if not dry_run:
        db_session.flush()
    return stored


def persist_article_suggestions(db_session, article: Article, *, dry_run=False, outcomes=None) -> list[ResearchSuggestion]:
    """Идемпотентное извлечение и планирование без отмены решений редактора."""
    profile_kind = article.profile.kind if article.profile is not None else None
    candidates = extract_research_suggestions(article.content, profile_kind=profile_kind)
    return persist_extracted_suggestions(db_session, article, candidates, ("profile", "event"),
                                         dry_run=dry_run, outcomes=outcomes)


def pending_article_suggestions(db_session, article_id: int) -> list[ResearchSuggestion]:
    return db_session.query(ResearchSuggestion).filter(
        ResearchSuggestion.article_id == article_id,
        ResearchSuggestion.suggestion_type.notin_(("ocr_entity","correction")),  # закрытая очередь только через actor-aware API
        ResearchSuggestion.status == "pending",
    ).order_by(ResearchSuggestion.confidence.desc(), ResearchSuggestion.id.asc()).all()


def reject_suggestion(db_session, row: ResearchSuggestion, user_id: int | None) -> None:
    row.status = "rejected"
    row.reviewed_by = user_id
    row.reviewed_at = datetime.utcnow()


def accept_event_suggestion(db_session, article: Article, row: ResearchSuggestion, user_id: int | None) -> HistoricalEvent:
    if row.article_id != article.id or row.suggestion_type != "event":
        raise ValueError("Это предложение нельзя принять как историческое событие.")
    payload = json.loads(row.payload_json)
    event_type = payload.get("event_type")
    if event_type not in EVENT_TYPES:
        raise ValueError("Неизвестный тип исторического события.")

    identity = {
        "origin_article_id": article.id,
        "event_type": event_type,
        "start_year": payload.get("start_year"),
        "start_month": payload.get("start_month"),
        "start_day": payload.get("start_day"),
        "end_year": payload.get("end_year"),
        "end_month": payload.get("end_month"),
        "end_day": payload.get("end_day"),
        "title": payload.get("title") or "Историческое событие",
    }
    event = db_session.query(HistoricalEvent).filter_by(**identity).one_or_none()
    if event is None:
        event = HistoricalEvent(
            **identity,
            description=payload.get("description") or row.evidence_text,
            date_qualifier=payload.get("date_qualifier") or "unknown",
        )
        db_session.add(event)
        db_session.flush()
        if article.profile is not None and article.profile.entity is not None:
            event.participants.append(
                HistoricalEventParticipant(entity_id=article.profile.entity.id, role="subject")
            )

    row.status = "accepted"
    row.reviewed_by = user_id
    row.reviewed_at = datetime.utcnow()
    return event
