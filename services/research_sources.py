"""Normalize legacy article source rows into reusable sources and citations."""
from __future__ import annotations

import hashlib
import json
import re
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from components.models.source import ArticleCitation, ResearchSource
from services.article_footnotes import validate_markers
from utils.html_sanitizer import CITATION_KEY_RE


CANONICAL_SOURCE_FIELDS = (
    "title", "publication", "publication_year", "issue", "archive_code", "url",
)


def _text(value):
    if value is None:
        return None
    value = re.sub(r"\s+", " ", str(value)).strip()
    return value or None


def infer_source_type(source: dict) -> str:
    if _text(source.get("archive_code")):
        return "archive"
    if _text(source.get("publication")) or source.get("publication_year"):
        return "publication"
    if _text(source.get("url")):
        return "web"
    return "other"


def canonical_source_data(source: dict) -> dict:
    return {
        "source_type": infer_source_type(source),
        "title": _text(source.get("title")) or "Источник",
        "publication": _text(source.get("publication")),
        "publication_year": source.get("publication_year"),
        "issue": _text(source.get("issue")),
        "archive_code": _text(source.get("archive_code")),
        "url": _text(source.get("url")),
    }


def _fingerprint(canonical: dict, *, legacy_url=False) -> str:
    normalized = {
        key: (value.casefold() if isinstance(value, str) else value)
        for key, value in canonical.items()
    }
    if canonical["url"] and not legacy_url:
        # A URL path or query can be case-sensitive. Keep the old hash
        # namespace separate even when every letter in a URL is lowercase.
        normalized["url"] = canonical["url"]
        normalized["url_identity"] = "exact-v2"
    raw = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def source_fingerprint(source: dict) -> str:
    """Stable identity; pages and notes are citation-local."""
    return _fingerprint(canonical_source_data(source))


def _find_source(db_session, fingerprint: str) -> ResearchSource | None:
    return (
        db_session.query(ResearchSource)
        .filter(ResearchSource.fingerprint == fingerprint)
        .one_or_none()
    )


def get_or_create_source(db_session, source: dict, *, legacy_backfill_only=False) -> ResearchSource:
    """Reuse an exact source identity and tolerate a concurrent first insert.

    The database unique constraint remains authoritative.  The nested
    transaction isolates a fingerprint collision to a savepoint, so the outer
    article edit is not rolled back when another request creates the same source
    between our initial SELECT and INSERT.
    """
    canonical = canonical_source_data(source)
    fingerprint = _fingerprint(canonical)
    existing = _find_source(db_session, fingerprint)
    if existing is not None:
        return existing
    if canonical["url"]:
        # Preserve old source IDs without treating a different URL path as
        # equivalent, or rewriting a source already referenced by another article.
        legacy = _find_source(db_session, _fingerprint(canonical, legacy_url=True))
        if legacy is not None and legacy.url == canonical["url"]:
            return legacy
    try:
        with db_session.begin_nested():
            result = ResearchSource(fingerprint=fingerprint, legacy_backfill_only=legacy_backfill_only, **canonical)
            db_session.add(result)
            db_session.flush()
        return result
    except IntegrityError:
        # Under READ COMMITTED the competing transaction is visible after its
        # winning INSERT commits.  If the constraint failure had another cause,
        # do not hide it behind a misleading source lookup.
        existing = _find_source(db_session, fingerprint)
        if existing is not None:
            return existing
        raise


def sync_article_citations(db_session, article, source_rows: list[dict]) -> None:
    """Mirror the editor's source rows into the new normalized research layer."""
    current = {citation.citation_key: citation for citation in article.citations}
    rows = {}
    for position, source in enumerate(source_rows):
        key = source.get("citation_key") or str(uuid4())
        if not isinstance(key, str) or not CITATION_KEY_RE.fullmatch(key) or key in rows:
            raise ValueError("Некорректный или повторяющийся идентификатор сноски.")
        rows[key] = (position, source)
    validate_markers(article.content, rows)
    # Scope identity by article; retain matching citation rows on edit/reorder.
    for key, citation in current.items():
        if key not in rows:
            article.citations.remove(citation)
    for key, (position, source) in rows.items():
        resolved_source = get_or_create_source(db_session, source)
        citation = current.get(key)
        if citation is None:
            citation = ArticleCitation(citation_key=key)
            article.citations.append(citation)
        citation.source = resolved_source
        citation.pages = _text(source.get("pages"))
        citation.quote = source.get("quote")
        citation.note = source.get("note")
        citation.position = position
