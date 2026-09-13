from flask import jsonify
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article


class ArticleVersionView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        return jsonify({
            "article_id": article.id,
            "updated_at": article.updated_at.isoformat() if article.updated_at else None,
        })
