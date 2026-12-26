from flask import Response, render_template
from flask.views import MethodView
from sqlalchemy import func

from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category
from components.models.historical_entity import HistoricalEntity
from components.models.research import ArticleProfile
from services.historical_entities import public_endpoint_for_kind
from services.public_content import get_public_article_directory
from services.public_sources import public_source_sitemap_ids
from services.dictionary import public_dictionary_sitemap_ids
from setting import config
from utils.seo import article_public_url, category_is_indexable, public_url_for


class Sitemap(MethodView):
    @get_session
    def get(self, db_session):
        """Return only canonical, indexable public URLs."""
        # У публикации есть редакционная дата, но публичная страница включает
        # независимо изменяемые источники, связи, оценки и права доступности.
        # Удаление последнего свидетельства не имеет собственной отметки времени.
        # Ни MAX дат оставшихся объектов, ни время генерации не являются
        # достоверным lastmod полной страницы. Поле sitemap необязательно.
        pages = [
            {"url": public_url_for(endpoint)}
            for endpoint in ("public.home", "public.alphabetical", "public.historical_map", "public.calendar")
        ]

        # Truly empty leaf categories add crawl volume without useful indexable
        # content. Parents and categories with a description remain valid landing
        # pages even when articles live only in descendants.
        parent_ids = {
            parent_id
            for (parent_id,) in db_session.query(Category.parent_id)
            .filter(Category.parent_id.isnot(None))
            .distinct()
            .all()
        }
        categories = (
            db_session.query(
                Category,
                func.count(Article.id).label("published_count"),
            )
            .outerjoin(
                Article,
                (Article.category_id == Category.id)
                & (Article.status == "published"),
            )
            .group_by(Category.id)
            .order_by(Category.id)
            .all()
        )
        for category, published_count in categories:
            if not category_is_indexable(
                category.description, published_count, category.id in parent_ids
            ):
                continue
            pages.append(
                {
                    "url": public_url_for(
                        "public.articles_by_category", category_slug=category.slug
                    ),
                }
            )

        for article in get_public_article_directory(db_session).items:
            pages.append(
                {
                    "url": article_public_url(article),
                }
            )

        # Canonical research cards are first-class public pages. Include only
        # entities backed by at least one published article, matching the same
        # visibility rule used by get_public_entity().
        entity_rows = (
            db_session.query(
                HistoricalEntity.id,
                HistoricalEntity.kind,
                HistoricalEntity.slug,
            )
            .join(
                ArticleProfile,
                ArticleProfile.entity_id == HistoricalEntity.id,
            )
            .join(Article, Article.id == ArticleProfile.article_id)
            .filter(
                Article.status == "published",
                HistoricalEntity.kind.in_(("person", "church", "place")),
            )
            .group_by(
                HistoricalEntity.id,
                HistoricalEntity.kind,
                HistoricalEntity.slug,
            )
            .order_by(HistoricalEntity.kind, HistoricalEntity.slug)
            .all()
        )
        for row in entity_rows:
            endpoint = public_endpoint_for_kind(row.kind)
            if endpoint is None:
                continue
            pages.append(
                {
                    "url": public_url_for(endpoint, entity_slug=row.slug),
                }
            )

        # Каталог и карточки источников имеют собственные канонические URL.
        pages.append({"url": public_url_for("public.source_catalog")})
        for source_id in public_source_sitemap_ids(db_session):
            pages.append({"url": public_url_for("public.source_detail", source_id=source_id)})

        # Действующие определения A07 имеют собственные канонические URL.
        # Используем тот же SQL-снимок подтверждения, что сама карточка:
        # отзыв статьи, цитаты или определения исключает URL без N+1.
        pages.append({"url": public_url_for("public.dictionary_catalog")})
        for entry_id in public_dictionary_sitemap_ids(db_session):
            pages.append({"url": public_url_for("public.dictionary_detail", entry_id=entry_id)})

        xml = render_template("public/sitemap.xml", pages=pages)
        response = Response(xml, mimetype="application/xml")
        response.headers["Cache-Control"] = "public, max-age=900"
        return response


class Robots(MethodView):
    def get(self):
        body = "\n".join(
            [
                "User-agent: *",
                "Disallow: /search/suggest",
                "Disallow: /special/track-view",
                "Allow: /",
                "",
                f"Sitemap: {public_url_for('public.sitemap')}",
                "",
            ]
        )
        response = Response(body, mimetype="text/plain")
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response


class IndexNowKey(MethodView):
    def get(self):
        if not config.INDEXNOW_KEY:
            return Response(status=404)
        response = Response(
            config.INDEXNOW_KEY,
            mimetype="text/plain",
        )
        response.headers["Cache-Control"] = "public, max-age=3600"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

