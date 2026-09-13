from flask import jsonify, request
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.collaboration import ArticleDraft
from utils.html_sanitizer import sanitize_rich_html


class ArticleContentAutosaveView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session):
        article_id = request.form.get("article_id", type=int)
        draft_token = (request.form.get("draft_token") or "").strip()[:64] or None
        article = Article.get_by_id(db_session, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        if article is None and not draft_token:
            return jsonify({"error": "Не указан черновик"}), 400
        payload = {
            "title": (request.form.get("title") or "")[:255],
            "content": str(sanitize_rich_html((request.form.get("content") or "")[:2_000_000])),
            "slug": (request.form.get("slug") or "")[:255],
        }
        draft = ArticleDraft.save_for(
            db_session,
            current_user.id,
            payload=payload,
            article_id=article.id if article else None,
            draft_token=draft_token,
            base_updated_at=article.updated_at if article else None,
        )
        db_session.commit()
        return jsonify({"saved": True, "saved_at": draft.updated_at.isoformat()})
