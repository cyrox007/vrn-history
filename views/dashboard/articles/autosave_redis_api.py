import json
from datetime import datetime

from flask import jsonify, request
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from setting import config
from utils.html_sanitizer import sanitize_rich_html


DRAFT_TTL_SECONDS = 30 * 24 * 60 * 60


def _key(user_id, article_id=None, draft_token=None):
    if article_id:
        return f"{config.CACHE_KEY_PREFIX}article-draft:{user_id}:article:{article_id}"
    token = (draft_token or "").strip()[:64]
    if not token:
        raise ValueError("Не указан идентификатор черновика")
    return f"{config.CACHE_KEY_PREFIX}article-draft:{user_id}:new:{token}"


def _text(form, name, limit):
    return (form.get(name) or "")[:limit]


def _payload(form):
    return {
        "title": _text(form, "title", 255),
        "content": str(sanitize_rich_html(_text(form, "content", 2_000_000))),
        "slug": _text(form, "slug", 255),
        "category_id": _text(form, "category_id", 20),
        "tags": _text(form, "tags", 4000),
        "status": _text(form, "status", 50),
        "commemoration_date": _text(form, "commemoration_date", 20),
        "commemoration_type": _text(form, "commemoration_type", 50),
        "active_tab": _text(form, "active_tab", 32),
    }


class ArticleAutosaveRedisView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session):
        article_id = request.form.get("article_id", type=int)
        article = Article.get_by_id(db_session, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        try:
            key = _key(current_user.id, article_id, request.form.get("draft_token"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        saved_at = datetime.utcnow().isoformat()
        value = {
            "fields": _payload(request.form),
            "saved_at": saved_at,
            "base_updated_at": article.updated_at.isoformat() if article and article.updated_at else None,
        }
        config.redis.setex(key, DRAFT_TTL_SECONDS, json.dumps(value, ensure_ascii=False))
        return jsonify({"saved": True, "saved_at": saved_at})

    @login_required
    @get_session
    def get(self, current_user, db_session):
        article_id = request.args.get("article_id", type=int)
        article = Article.get_by_id(db_session, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        try:
            key = _key(current_user.id, article_id, request.args.get("draft_token"))
        except ValueError:
            return jsonify({"draft": None})
        raw = config.redis.get(key)
        if not raw:
            return jsonify({"draft": None})
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        draft = json.loads(raw)
        recoverable = True
        if article and article.updated_at and draft.get("saved_at"):
            try:
                recoverable = datetime.fromisoformat(draft["saved_at"]) > article.updated_at
            except ValueError:
                recoverable = False
        draft["recoverable"] = recoverable
        return jsonify({"draft": draft})

    @login_required
    def delete(self, current_user):
        article_id = request.args.get("article_id", type=int)
        try:
            key = _key(current_user.id, article_id, request.args.get("draft_token"))
        except ValueError:
            return jsonify({"discarded": False}), 400
        config.redis.delete(key)
        return jsonify({"discarded": True})
