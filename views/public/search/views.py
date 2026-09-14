from flask import jsonify, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from services.historical_entities import public_endpoint_for_kind
from services.public_search import ENTITY_KIND_LABELS, search_public_entities
from utils.search import search_articles


class SearchAjaxView(MethodView):
    @get_session
    def get(self, db_session):
        query = request.args.get("q", "").strip()
        if len(query) < 2:
            return jsonify([])

        suggestions = []
        entities = search_public_entities(db_session, query, limit=3)
        for entity in entities:
            endpoint = public_endpoint_for_kind(entity.kind)
            if not endpoint:
                continue
            suggestions.append({
                "title": entity.canonical_name,
                "url": url_for(endpoint, entity_slug=entity.slug),
                "result_type": "entity",
                "type_label": ENTITY_KIND_LABELS.get(entity.kind, "Объект"),
                "category": "",
                "author": "",
            })

        article_limit = max(0, 5 - len(suggestions))
        results = search_articles(
            query,
            limit=article_limit,
            db_session=db_session,
            Article=Article,
        ) if article_limit else []

        for result in results:
            if result.get("category_slug"):
                article_url = url_for(
                    "public.article_detail_with_category",
                    category_slug=result["category_slug"],
                    article_slug=result["slug"],
                )
            else:
                article_url = url_for("public.article_detail", article_slug=result["slug"])

            suggestions.append({
                "title": result["title"],
                "url": article_url,
                "result_type": "article",
                "type_label": "Статья",
                "category": result.get("category", ""),
                "author": result.get("author", ""),
            })
        return jsonify(suggestions)
