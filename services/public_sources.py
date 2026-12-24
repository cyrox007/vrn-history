"""Public reverse bibliography, built from published evidence rather than stored counts."""
from collections import defaultdict

from pydantic import BaseModel
from sqlalchemy import String, and_, cast, func, or_, select, union

from components.models.article import Article
from components.models.archive_page import ArchivePage
from components.models.archive_classification import ArchiveClassification
from components.models.category import Category
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EventCitation, HistoricalEvent, HistoricalEventParticipant
from components.models.research import ArticleSource
from components.models.source import ArticleCitation, ResearchSource, SOURCE_TYPES
from services.article_footnotes import article_markers, citation_marker_numbers
from services.bibliographic_formatter import DIGITAL_COPY_PATTERN, locator_text, source_reference
from services.historical_entities import (
    format_historical_event_date, public_event_visibility,
)
from services.research_sources import CANONICAL_SOURCE_FIELDS
from utils.content_cache import get_cached_schema
from utils.html_sanitizer import sanitize_rich_html


class _SourcePage(BaseModel):
    items: list[dict]
    page: int
    pages: int
    total: int


class _SourceDetail(_SourcePage):
    source: dict
    events: list[dict]
    relations: list[dict]


def _legacy_matches(article_id=None, source_id=None):
    """Match only exact, identifiable legacy rows to one existing source ID.

    The canonical ID is selected after ambiguity checking across all sources,
    including sources not presently public. URL equality is case-sensitive.
    A catalogue row introduced by bulk backfill requires explicit native
    evidence: otherwise a rolled-back flat row would republish that source.
    """
    def present(field):
        return func.nullif(func.trim(field), "").is_not(None)

    comparisons = []
    for field in CANONICAL_SOURCE_FIELDS:
        old, new = getattr(ArticleSource, field), getattr(ResearchSource, field)
        if field != "publication_year":
            old, new = (func.nullif(func.trim(value), "") for value in (old, new))
        comparisons.append(old.is_not_distinct_from(new))
    # Retain an indexable exact title predicate as well as null-safe optional comparisons.
    comparisons[0] = func.trim(ArticleSource.title) == ResearchSource.title
    query = (
        select(
            ArticleSource.id.label("legacy_id"),
            ArticleSource.article_id.label("article_id"),
            func.min(ResearchSource.id).label("source_id"),
        )
        .select_from(ArticleSource)
        .join(Article, Article.id == ArticleSource.article_id)
        .join(ResearchSource, and_(*comparisons))
        .where(
            Article.status == "published",
            or_(
                present(ArticleSource.archive_code),
                present(ArticleSource.url),
                and_(present(ArticleSource.publication), ArticleSource.publication_year.is_not(None), present(ArticleSource.issue)),
            ),
        )
        .group_by(ArticleSource.id, ArticleSource.article_id)
        .having(
            func.count(ResearchSource.id) == 1,
            func.count(ResearchSource.id).filter(ResearchSource.legacy_backfill_only.is_(False)) == 1,
        )
    )
    if article_id is not None:
        query = query.where(ArticleSource.article_id == article_id)
    matches = query.subquery()
    if source_id is None:
        return matches
    return select(matches).where(matches.c.source_id == source_id).subquery()


def _public_uses(source_id=None):
    native = select(
        ArticleCitation.source_id.label("source_id"),
        ArticleCitation.article_id.label("article_id"),
    ).join(Article, Article.id == ArticleCitation.article_id).where(Article.status == "published")
    if source_id is not None:
        native = native.where(ArticleCitation.source_id == source_id)
    legacy = _legacy_matches(source_id=source_id)
    return union(native, select(legacy.c.source_id, legacy.c.article_id)).subquery()


_EVENT_LABELS = {
    "birth": "Рождение", "death": "Смерть", "ordination": "Рукоположение",
    "appointment": "Назначение", "service": "Служение", "founded": "Основание",
    "consecrated": "Освящение", "closed": "Закрытие", "destroyed": "Утрата",
    "restored": "Восстановление", "other": "Событие",
}


def _public_event_citations(*fields):
    return (
        select(*fields).select_from(EventCitation)
        .join(HistoricalEvent, HistoricalEvent.id == EventCitation.event_id)
        .join(HistoricalEventParticipant, HistoricalEventParticipant.event_id == HistoricalEvent.id)
        .join(HistoricalEntity, HistoricalEntity.id == HistoricalEventParticipant.entity_id)
        .where(public_event_visibility())
    )


def _public_events_for_source(db_session, source_id):
    rows = db_session.execute(
        _public_event_citations(HistoricalEvent, HistoricalEntity.kind, HistoricalEntity.slug, EventCitation.pages)
        .where(EventCitation.source_id == source_id)
        .order_by(HistoricalEvent.start_year.asc().nulls_last(), HistoricalEvent.id,
                  HistoricalEntity.id, EventCitation.position, EventCitation.id)
    )
    events = {}
    seen = defaultdict(set)
    for event, kind, slug, pages in rows:
        item = events.setdefault(event.id, {
            "event_id": event.id, "title": _EVENT_LABELS.get(event.event_type, "Событие"),
            "date": format_historical_event_date(event), "entity_kind": kind,
            "entity_slug": slug, "pages": "",
        })
        locator = locator_text(pages)
        if locator and locator not in seen[event.id]:
            item["pages"] = " · ".join(filter(None, (item["pages"], locator)))
            seen[event.id].add(locator)
    return list(events.values())


def _standalone_source_ids(source_ids=None):
    query = select(ArchiveClassification.source_id).where(ArchiveClassification.is_public.is_(True))
    return query if source_ids is None else query.where(ArchiveClassification.source_id.in_(source_ids))


def _source_has_archive_pages():
    # Использовать только в уже ограниченной открытыми источниками выборке.
    return select(ArchivePage.id).where(ArchivePage.source_id == ResearchSource.id,
                                       ArchivePage.is_public.is_(True)).exists()


def _source_data(source, count, has_archive=False):
    ref = source_reference(source)
    return {
        "id": source.id, "title": source.title, "source_type": source.source_type,
        "publication": source.publication, "publication_year": source.publication_year,
        "issue": source.issue, "archive_code": source.archive_code, "reference": ref.text,
        "url": ref.url, "article_count": count, "has_archive": bool(has_archive),
    }


def _page(total, page, per_page):
    pages = max(1, (total + per_page - 1) // per_page)
    return min(page, pages), pages


def get_public_sources(db_session, page=1, q="", source_type="", year=None, digital=None, per_page=24):
    page, per_page = max(1, page), min(100, max(1, per_page))
    q = " ".join((q or "").split())[:160]
    source_type = source_type if source_type in SOURCE_TYPES else ""

    def load():
        uses = _public_uses()
        counts = select(uses.c.source_id, func.count().label("article_count")).group_by(uses.c.source_id).subquery()
        event_sources = _public_event_citations(EventCitation.source_id).distinct().subquery()
        has_archive = _source_has_archive_pages()
        query = (
            select(ResearchSource, func.coalesce(counts.c.article_count, 0).label("article_count"),
                   has_archive.label("has_archive"))
            .outerjoin(counts, counts.c.source_id == ResearchSource.id)
            .outerjoin(event_sources, event_sources.c.source_id == ResearchSource.id)
            .where(or_(counts.c.source_id.is_not(None), event_sources.c.source_id.is_not(None),
                       ResearchSource.id.in_(_standalone_source_ids())))
        )
        if q:
            query = query.where(or_(*(field.icontains(q, autoescape=True) for field in (
                ResearchSource.title, ResearchSource.publication, ResearchSource.issue,
                ResearchSource.archive_code, cast(ResearchSource.publication_year, String),
            ))))
        if source_type:
            query = query.where(ResearchSource.source_type == source_type)
        if year is not None:
            query = query.where(ResearchSource.publication_year == year)
        if digital is not None:
            url = func.coalesce(func.trim(ResearchSource.url), "")
            if db_session.bind.dialect.name == "postgresql":
                url = url.collate("C")
            has_copy = or_(url.regexp_match(DIGITAL_COPY_PATTERN), has_archive)
            query = query.where(has_copy if digital else ~has_copy)
        total = db_session.scalar(select(func.count()).select_from(query.subquery()))
        current, pages = _page(total, page, per_page)
        rows = db_session.execute(query.order_by(ResearchSource.title, ResearchSource.id)
                                  .offset((current - 1) * per_page).limit(per_page))
        return _SourcePage(items=[_source_data(src, count, has_archive) for src, count, has_archive in rows], page=current, pages=pages, total=total)

    return get_cached_schema(
        db_session, f"sources:{page}:{per_page}:{source_type}:{year}:{digital}:{q}", _SourcePage, load,
    ).model_dump()


def get_public_source(db_session, source_id, page=1, per_page=20):
    page, per_page = max(1, page), min(100, max(1, per_page))

    def load():
        uses = _public_uses(source_id)
        count = db_session.scalar(select(func.count()).select_from(uses))
        events = _public_events_for_source(db_session, source_id)
        if not count and not events and db_session.scalar(_standalone_source_ids({source_id})) is None:
            return None
        source_row = db_session.execute(select(ResearchSource, _source_has_archive_pages())
                                        .where(ResearchSource.id == source_id)).one_or_none()
        if source_row is None:
            return None
        source, has_archive = source_row
        current, pages = _page(count, page, per_page)
        rows = db_session.execute(
            select(Article.id, Article.title, Article.slug, Article.content, Category.slug.label("category_slug"))
            .join(uses, uses.c.article_id == Article.id)
            .outerjoin(Category, Category.id == Article.category_id)
            .where(Article.status == "published")
            .order_by(Article.created_at.desc(), Article.id.desc())
            .offset((current - 1) * per_page).limit(per_page)
        ).all()
        article_ids = [article.id for article in rows]
        all_citations = db_session.execute(
            select(ArticleCitation.article_id, ArticleCitation.citation_key, ArticleCitation.source_id, ArticleCitation.pages)
            .where(ArticleCitation.article_id.in_(article_ids))
            .order_by(ArticleCitation.article_id, ArticleCitation.position, ArticleCitation.id)
        )
        by_article = defaultdict(dict)
        for citation in all_citations:
            by_article[citation.article_id][citation.citation_key] = citation
        legacy = _legacy_matches(source_id=source_id)
        legacy_rows = db_session.execute(
            select(legacy.c.article_id, ArticleSource.pages)
            .join(ArticleSource, ArticleSource.id == legacy.c.legacy_id)
            .where(legacy.c.article_id.in_(article_ids))
            .order_by(ArticleSource.position, ArticleSource.id)
        )
        fallback = defaultdict(list)
        for article_id, locator in legacy_rows:
            fallback[article_id].append(locator_text(locator))
        items = []
        for article in rows:
            citations = by_article[article.id]
            # Like render_article_footnotes: only the first surviving, known marker
            # assigns a number; repeat markers do not advance the count.
            numbers = citation_marker_numbers(article_markers(sanitize_rich_html(article.content)), citations)
            links = []
            for key, citation in citations.items():
                if citation.source_id == source_id:
                    number = numbers.get(key)
                    links.append({"pages": locator_text(citation.pages),
                                  "anchor": f"footnote-{number}" if number else "sources-heading"})
            seen_pages = {link["pages"] for link in links}
            for locator in fallback[article.id]:
                if locator not in seen_pages:
                    links.append({"pages": locator, "anchor": "sources-heading"})
                    seen_pages.add(locator)
            items.append({"id": article.id, "title": article.title, "slug": article.slug,
                          "category_slug": article.category_slug, "citations": links})
        return _SourceDetail(
            source=_source_data(source, count, has_archive), items=items, page=current, pages=pages, total=count,
            events=events, relations=[],
        )

    result = get_cached_schema(db_session, f"source:{source_id}:{page}:{per_page}", _SourceDetail, load)
    return result.model_dump() if result else None


def get_public_source_ids(db_session, article):
    """Legacy bibliography IDs that may link to the public reverse catalogue."""
    matches = _legacy_matches(article_id=article.id)
    return dict(db_session.execute(select(matches.c.legacy_id, matches.c.source_id)).all())


def public_research_source_query(source_ids=None):
    """Единая выборка источников с открытыми публикациями или событиями."""
    uses = _public_uses()
    articles = select(uses.c.source_id)
    events = _public_event_citations(EventCitation.source_id)
    if source_ids is not None:
        articles = articles.where(uses.c.source_id.in_(source_ids))
        events = events.where(EventCitation.source_id.in_(source_ids))
    return union(articles, events)


def public_catalog_source_query(source_ids=None):
    """Каталог: прежнее открытое свидетельство ИЛИ самостоятельное разрешение.
    Не использовать как доказательство опубликованности исторического утверждения.
    """
    evidence = public_research_source_query(source_ids).subquery()
    return union(select(evidence.c.source_id), _standalone_source_ids(source_ids))


def public_research_source_ids(db_session, source_ids):
    """Проверить наличие открытого научного свидетельства, без публичного кеша."""
    ids = set(source_ids)
    if not ids:
        return set()
    return set(db_session.scalars(public_research_source_query(ids)))


def public_source_sitemap_ids(db_session):
    """Возвращать лишь действующие канонические ID без N+1 и чтения кеша."""
    visible = public_catalog_source_query().subquery()
    return db_session.scalars(
        select(ResearchSource.id).join(visible, visible.c.source_id == ResearchSource.id)
        .order_by(ResearchSource.id)
    ).all()
