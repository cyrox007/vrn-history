"""Deterministic interpretation of simple Russian historical search questions.

The interpreter intentionally recognises only concepts that map directly to
existing structured data. It does not guess missing facts or perform free-form
semantic search.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from utils.search import normalize_query
from services.archive_ocr import normalize_transcription


EVENT_KEYWORDS = {
    "service": ("служить", "служение"),
    "appointment": ("назначить", "назначение"),
    "ordination": ("рукоположить", "рукоположение"),
    "birth": ("родиться", "рождение"),
    "death": ("умереть", "смерть"),
    "founded": ("основать", "основание"),
    "consecrated": ("освятить", "освящение"),
    "closed": ("закрыть", "закрытие"),
    "destroyed": ("разрушить", "разрушение"),
    "restored": ("восстановить", "восстановление"),
}

_RANGE_RE = re.compile(
    r"(?<!\d)(\d{3,4})\s*(?:[-–—]|по|до)\s*(\d{3,4})(?!\d)",
    re.IGNORECASE,
)
_DECADE_RE = re.compile(
    r"(?<!\d)(\d{3})0\s*[-–—]?\s*(?:е|х)(?![A-Za-zА-Яа-яЁё0-9])",
    re.IGNORECASE,
)
_YEAR_WITH_CONTEXT_RE = re.compile(
    r"(?:\bв\s+)?(?<!\d)(\d{3,4})(?!\d)\s*(?:г(?:од(?:у|а)?|\.)?)\b",
    re.IGNORECASE,
)
_YEAR_AFTER_PREPOSITION_RE = re.compile(
    r"\b(?:в|за|на)\s+(\d{3,4})(?!\d)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class HistoricalQueryInterpretation:
    kind: str | None = None
    event_type: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    place_entity_id: int | None = None
    place_label: str | None = None
    warnings: tuple[str, ...] = ()
    identity_query: str | None = None

    @property
    def recognized(self) -> bool:
        return any((
            self.identity_query,
            self.kind,
            self.event_type,
            self.year_from is not None,
            self.year_to is not None,
            self.place_entity_id is not None,
        ))


def _contains_phrase(normalized_question: str, phrase: str) -> bool:
    haystack = f" {normalized_question} "
    needle = f" {normalize_query(phrase)} "
    return needle.strip() != "" and needle in haystack


def _infer_kind(normalized_question: str) -> str | None:
    tokens = set(normalized_question.split())
    if "кто" in tokens:
        return "person"
    if "какой" in tokens and ({"храм", "церковь"} & tokens):
        return "church"
    if "какой" in tokens and "место" in tokens:
        return "place"
    return None


def _infer_event_type(normalized_question: str) -> str | None:
    for event_type, keywords in EVENT_KEYWORDS.items():
        if any(_contains_phrase(normalized_question, keyword) for keyword in keywords):
            return event_type
    return None


def _valid_year(value: int) -> bool:
    return 1 <= value <= 2100


def _infer_period(question: str) -> tuple[int | None, int | None]:
    match = _RANGE_RE.search(question)
    if match:
        year_from, year_to = (int(match.group(1)), int(match.group(2)))
        if _valid_year(year_from) and _valid_year(year_to) and year_from <= year_to:
            return year_from, year_to

    match = _DECADE_RE.search(question)
    if match:
        year_from = int(f"{match.group(1)}0")
        if _valid_year(year_from) and _valid_year(year_from + 9):
            return year_from, year_from + 9

    for pattern in (_YEAR_WITH_CONTEXT_RE, _YEAR_AFTER_PREPOSITION_RE):
        match = pattern.search(question)
        if match:
            year = int(match.group(1))
            if _valid_year(year):
                return year, year
    return None, None


def _match_place(normalized_question: str, places) -> tuple[object | None, str | None]:
    candidates = []
    padded_question = f" {normalized_question} "
    for place in places:
        normalized_name = normalize_query(normalize_transcription(getattr(place, "canonical_name", "") or ""))
        if not normalized_name:
            continue
        if f" {normalized_name} " in padded_question:
            candidates.append((len(normalized_name.split()), len(normalized_name), place))

    if not candidates:
        return None, None

    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    best_score = candidates[0][:2]
    best = [row[2] for row in candidates if row[:2] == best_score]
    if len(best) > 1:
        return None, "Название места в вопросе неоднозначно; выберите место вручную."
    return best[0], None


def interpret_historical_query(question: str, places, *, places_limited=False) -> HistoricalQueryInterpretation:
    """Interpret a narrow, explainable subset of Russian historical questions."""
    question = " ".join(str(question or "").split())
    if not question:
        return HistoricalQueryInterpretation()

    named = re.fullmatch(r"(?:найти|сравнить источники|сопоставить версии)\s*:\s*(.+)", question, re.IGNORECASE)
    if named:
        return HistoricalQueryInterpretation(identity_query=named.group(1).strip())
    normalized_question = normalize_query(normalize_transcription(question))
    kind = _infer_kind(normalized_question)
    event_type = _infer_event_type(normalized_question)
    year_from, year_to = _infer_period(question)
    # A truncated catalogue cannot reliably distinguish homonyms or
    # establish that a place is absent. Keep non-place interpretation, but
    # do not silently broaden a question containing a possible location.
    if places_limited:
        place = None
        unresolved = question
        if year_from is not None:
            for pattern in (_RANGE_RE, _DECADE_RE, _YEAR_WITH_CONTEXT_RE, _YEAR_AFTER_PREPOSITION_RE):
                unresolved = pattern.sub(" ", unresolved)
        grammar = {"кто", "какой", "храм", "церковь", "место", "быть", "в", "за", "на", "год", "период", "и"}
        grammar.update(token for words in EVENT_KEYWORDS.values() for word in words
                       for token in normalize_query(word).split())
        possible_location = set(normalize_query(normalize_transcription(unresolved)).split()) - grammar
        place_warning = ("Место нельзя уверенно распознать при ограниченном списке; выберите его вручную."
                         if possible_location else None)
    else:
        place, place_warning = _match_place(normalized_question, places)
    warnings = (place_warning,) if place_warning else ()
    event_matches = [key for key, words in EVENT_KEYWORDS.items()
                     if any(_contains_phrase(normalized_question, word) for word in words)]
    if len(event_matches)>1:
        warnings += ("Несколько исторических событий в вопросе; выберите факт вручную.",)

    return HistoricalQueryInterpretation(
        kind=kind,
        event_type=event_type,
        year_from=year_from,
        year_to=year_to,
        place_entity_id=getattr(place, "id", None),
        place_label=getattr(place, "canonical_name", None),
        warnings=warnings,
    )
