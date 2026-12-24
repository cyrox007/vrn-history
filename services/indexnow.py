"""Best-effort IndexNow notifications for canonical public URLs."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import requests

from setting import config


logger = logging.getLogger(__name__)


def indexnow_key_url() -> str | None:
    """Return the canonical verification URL when IndexNow is enabled."""
    if not config.INDEXNOW_KEY:
        return None
    return f"{config.PUBLIC_BASE_URL.rstrip('/')}/{config.INDEXNOW_KEY}.txt"


def notify_indexnow(urls) -> int | None:
    """Notify Yandex about changed canonical URLs without breaking editorial saves.

    IndexNow is an indexing hint, not part of the article transaction. Network
    failures and non-success responses are logged and deliberately do not raise
    back into the admin save flow.
    """
    if not config.INDEXNOW_KEY:
        return None

    public = urlsplit(config.PUBLIC_BASE_URL)
    allowed_host = public.netloc.casefold()
    normalized = []
    seen = set()

    for value in urls or ():
        value = str(value or "").strip()
        if not value or value in seen:
            continue
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.casefold() != allowed_host:
            logger.warning("Skipping non-canonical IndexNow URL: %s", value)
            continue
        seen.add(value)
        normalized.append(value)

    if not normalized:
        return None

    payload = {
        "host": public.netloc,
        "key": config.INDEXNOW_KEY,
        "keyLocation": indexnow_key_url(),
        "urlList": normalized[:10000],
    }
    try:
        response = requests.post(
            config.INDEXNOW_ENDPOINT,
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=config.INDEXNOW_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.warning("IndexNow notification failed: %s", exc)
        return None

    if response.status_code not in {200, 202}:
        logger.warning(
            "IndexNow returned HTTP %s for %d URL(s)",
            response.status_code,
            len(normalized),
        )
    else:
        logger.info(
            "IndexNow accepted %d URL(s) with HTTP %s",
            len(normalized),
            response.status_code,
        )
    return response.status_code


def capture_article_pages(db, article_id):
    """Снимок материала одной публикации и её публичных обратных ссылок.

    None означает отключённое уведомление/неудачный снимок, {} — отсутствие
    публичной страницы. Не читать приватный HTML или библиографию черновика.
    """
    if not config.INDEXNOW_KEY:
        return None
    from sqlalchemy import select
    from components.models.article import Article
    from services.article_footnotes import article_markers, citation_marker_numbers
    from services.bibliographic_formatter import article_bibliography
    from services.public_content import get_public_article
    from services.public_historical_assertions import get_public_article_assertions
    from services.public_sources import get_public_source_ids
    from utils.html_sanitizer import sanitize_rich_html
    from utils.seo import article_public_url, public_url_for

    try:
        # SAVEPOINT: сбой необязательной диагностики не должен отменять запись.
        with db.begin_nested():
            slug = db.scalar(select(Article.slug).where(Article.id == article_id,
                                                         Article.status == "published")) if article_id else None
            if slug is None:
                return {}
            article = get_public_article(db, slug)
            if article is None:
                return {}
            url = article_public_url(article)
            bibliography = article_bibliography(
                article.sources, article.citations,
                legacy_source_ids=get_public_source_ids(db, article),
            )
            groups = get_public_article_assertions(db, article.id)
            result = {url: (article.model_dump(exclude={"updated_at"}), groups)}
            numbers = citation_marker_numbers(
                article_markers(sanitize_rich_html(article.content)),
                {citation.citation_key for citation in article.citations},
            )
            catalogue = []
            for entry in bibliography:
                if entry.source_id is None:
                    continue
                source_url = public_url_for("public.source_detail", source_id=entry.source_id)
                anchors = tuple((c.pages, numbers.get(c.citation_key))
                                for c in article.citations if c.source.id == entry.source_id)
                result[source_url] = (url, article.title, entry.reference,
                                      tuple(entry.locators), anchors)
                catalogue.append((entry.source_id, entry.reference))
            if catalogue:
                result[public_url_for("public.source_catalog")] = tuple(catalogue)
            if article.profile and article.profile.entity:
                card = capture_entity_card(db, article.profile.entity.id)
                if card is None:
                    return None
                result.update(card)
            return result
    except Exception as exc:
        logger.warning("Не удалось получить публичный снимок IndexNow: %s", type(exc).__name__)
        return None


def capture_assertion_pages(db, group_id):
    """Ограниченный снимок научной группы на публичных страницах сущности."""
    if not config.INDEXNOW_KEY:
        return None
    from sqlalchemy import or_, select
    from components.models import Article, ArticleProfile, Category, HistoricalAssertionGroup, HistoricalEntity
    from services.historical_entities import public_endpoint_for_kind
    from services.public_historical_assertions import get_public_entity_article_assertions, get_public_entity_assertions
    from utils.seo import article_public_url, public_url_for

    try:
        with db.begin_nested():
            group = db.get(HistoricalAssertionGroup, group_id) if group_id else None
            if group is None:
                return {}
            entity = db.get(HistoricalEntity, group.entity_id)
            profiles = select(ArticleProfile.article_id).where(ArticleProfile.entity_id == entity.id)
            rows = db.execute(select(Article.id, Article.slug, Category.slug.label("category_slug"))
                              .outerjoin(Category, Article.category_id == Category.id)
                              .where(Article.status == "published",
                                     or_(Article.id == entity.primary_article_id, Article.id.in_(profiles)))
                              .order_by(Article.id).limit(101)).all()
            # Не превращать одно редакторское решение в массовую переиндексацию.
            if len(rows) > 100:
                logger.warning("IndexNow: пропущен массовый снимок научной группы")
                return None
            material = get_public_entity_article_assertions(db, entity.id) if rows else ()
            result = {article_public_url(row._mapping): material for row in rows}
            endpoint = public_endpoint_for_kind(entity.kind)
            if endpoint and db.scalar(select(ArticleProfile.article_id).join(Article)
                                       .where(ArticleProfile.entity_id == entity.id,
                                              Article.status == "published").limit(1)) is not None:
                groups = get_public_entity_assertions(db, entity.id, exclude_parish=entity.kind == "church")
                if entity.kind == "church":
                    from services.parish_history import parish_card_snapshot
                    groups = (groups, parish_card_snapshot(db, entity.id))
                result[public_url_for(endpoint, entity_slug=entity.slug)] = groups
            return result
    except Exception as exc:
        logger.warning("Не удалось получить научный снимок IndexNow: %s", type(exc).__name__)
        return None


def changed_public_urls(before, after):
    """Только изменившийся видимый материал, включая прежний открытый URL."""
    if before is None or after is None:
        return []
    return sorted(url for url in before.keys() | after.keys()
                  if url not in before or url not in after or before[url] != after[url])


def notify_public_changes(db, *snapshots):
    """Вызывать только после успешного commit редакторской операции.

    Каждый элемент: (функция снимка, ID, снимок до изменения).
    Объединение исключает повтор одного URL от нескольких проекций.
    """
    if not config.INDEXNOW_KEY:
        return None
    try:
        # После commit читаем заново даже при expire_on_commit=False (испытатели).
        db.expire_all()
        urls = set()
        for capture, row_id, before in snapshots:
            if before is not None:
                urls.update(changed_public_urls(before, capture(db, row_id)))
        return notify_indexnow(sorted(urls)) if urls else None
    except Exception as exc:
        # Редакторская транзакция уже завершена, ошибка поискового сигнала
        # не должна выглядеть как неудачное сохранение.
        logger.warning("Не удалось уведомить IndexNow: %s", type(exc).__name__)
        return None


def capture_entity_card(db, entity_id):
    """Материал публичной карточки при принятии события/связи."""
    if not config.INDEXNOW_KEY:
        return None
    from components.models import HistoricalEntity
    from services.bibliographic_formatter import source_reference
    from services.historical_entities import get_public_entity, public_endpoint_for_kind, format_historical_event_date
    from services.historical_relations import public_entity_relations
    from services.public_historical_assertions import get_public_entity_assertions
    from utils.seo import article_public_url, public_url_for

    try:
        with db.begin_nested():
            entity = db.get(HistoricalEntity, entity_id) if entity_id else None
            endpoint = public_endpoint_for_kind(entity.kind) if entity is not None else None
            bundle = get_public_entity(db, entity.kind, entity.slug) if endpoint else None
            if bundle is None:
                return {}
            # Используем уже отфильтрованные публичные события и связи.
            events = tuple((e.id, e.event_type, e.title, e.description, e.place_text,
                            format_historical_event_date(e),
                            tuple((source_reference(c.source, pages=c.pages), c.quote)
                                  for c in e.citations)) for e in bundle.events)
            relations = tuple((r.label, r.other_entity.canonical_name,
                               r.other_entity.kind, r.other_entity.slug,
                               tuple((article_public_url(p.origin_article), p.note, p.evidence_text)
                                     for p in r.evidence))
                              for r in public_entity_relations(db, entity.id))
            profile = bundle.primary_profile
            material = (entity.canonical_name, tuple(getattr(profile, name) for name in (
                "alternate_names", "birth_date", "death_date", "church_rank", "secular_name",
                "location", "founded_year", "closed_year", "current_state")),
                tuple((article_public_url(a), a.title, a.preview_image) for a in bundle.articles),
                tuple(source_reference(source, pages=source.pages) for source in profile.article.sources),
                get_public_entity_assertions(db, entity.id, exclude_parish=entity.kind == "church"), events, relations)
            if entity.kind == "church":
                from services.parish_history import parish_card_snapshot
                material += (parish_card_snapshot(db, entity.id),)
            return {public_url_for(endpoint, entity_slug=entity.slug): material}
    except Exception as exc:
        logger.warning("Не удалось получить снимок карточки IndexNow: %s", type(exc).__name__)
        return None
