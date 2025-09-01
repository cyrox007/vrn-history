from flask import jsonify, request, url_for
from flask.views import MethodView

from utils.search import search_articles

class SearchAjaxView(MethodView):
    def get(self):
        query = request.args.get('q', '').strip()

        if not query or len(query) < 2:
            return jsonify([])

        # Импортируем search_articles из search_engine

        results = search_articles(query, limit=5)

        # Форматируем для JSON
        suggestions = []
        for r in results:
            suggestions.append({
                'title': r['title'],
                'url': url_for('public.article_detail', article_slug=r['slug']),
                'category': r.get('category', ''),
                'author': r.get('author', '')
            })

        return jsonify(suggestions)