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
from setting import config
from utils.seo import article_public_url, public_url_for


def _date_string(value):
    return value.strftime("%Y-%m-%d") if value else None


class Sitemap(MethodView):
    @get_session
    def get(self, db_session):
        """Return only canonical, indexable public URLs."""
        overall_last_update = db_session.query(
            func.max(func.coalesce(Article.updated_at, Article.created_at))
        ).filter(Article.status == "published").scalar()

        pages = [
            {
                "url": public_url_for("public.home"),
                "lastmod": _date_string(overall_last_update),
            },
            {
                "url": public_url_for("public.alphabetical"),
                "lastmod": _date_string(overall_last_update),
            },
            {
                "url": public_url_for("public.historical_map"),
                "lastmod": _date_string(overall_last_update),
            },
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
                func.max(func.coalesce(Article.updated_at, Article.created_at)).label(
                    "last_article_update"
                ),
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
        for category, published_count, last_update in categories:
            has_description = bool((category.description or "").strip())
            if (
                not published_count
                and category.id not in parent_ids
                and not has_description
            ):
                continue
            pages.append(
                {
                    "url": public_url_for(
                        "public.articles_by_category", category_slug=category.slug
                    ),
                    "lastmod": _date_string(last_update),
                }
            )

        for article in get_public_article_directory(db_session).items:
            updated = article.updated_at or article.created_at
            pages.append(
                {
                    "url": article_public_url(article),
                    "lastmod": _date_string(updated),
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
                HistoricalEntity.updated_at.label("entity_updated_at"),
                func.max(
                    func.coalesce(Article.updated_at, Article.created_at)
                ).label("last_article_update"),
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
                HistoricalEntity.updated_at,
            )
            .order_by(HistoricalEntity.kind, HistoricalEntity.slug)
            .all()
        )
        for row in entity_rows:
            endpoint = public_endpoint_for_kind(row.kind)
            if endpoint is None:
                continue
            candidates = [
                value
                for value in (row.entity_updated_at, row.last_article_update)
                if value is not None
            ]
            updated = max(candidates) if candidates else None
            pages.append(
                {
                    "url": public_url_for(endpoint, entity_slug=row.slug),
                    "lastmod": _date_string(updated),
                }
            )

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
