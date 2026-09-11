from flask import jsonify, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from utils.search import search_articles


class SearchAjaxView(MethodView):
    @get_session
    def get(self, db_session):
        query = request.args.get("q", "").strip()
        if len(query) < 2:
            return jsonify([])

        results = search_articles(query, limit=5, db_session=db_session, Article=Article)
        suggestions = []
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
                "category": result.get("category", ""),
                "author": result.get("author", ""),
            })
        return jsonify(suggestions)
