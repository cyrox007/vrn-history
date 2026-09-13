import json
import logging
from datetime import datetime

from flask import jsonify, request, session
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from setting import config
from utils.html_sanitizer import sanitize_rich_html

logger = logging.getLogger(__name__)
DRAFT_TTL_SECONDS = 30 * 24 * 60 * 60
MAX_FIELD_COUNT = 220
MAX_VALUES_PER_FIELD = 60
MAX_VALUE_LENGTH = 2_000_000


def _draft_key(user_id, article_id=None, draft_token=None):
    if article_id:
        return f"{config.CACHE_KEY_PREFIX}article-draft:{int(user_id)}:article:{int(article_id)}"
    token = (draft_token or "").strip()[:64]
    if not token:
        raise ValueError("Не указан идентификатор черновика")
    return f"{config.CACHE_KEY_PREFIX}article-draft:{int(user_id)}:new:{token}"


def _serialize_form(form):
    if len(form) > MAX_FIELD_COUNT:
        raise ValueError("Слишком много полей в черновике")
    result = {}
    for name, values in form.lists():
        if name in {"csrf_token", "article_id", "draft_token", "base_updated_at"}:
            continue
        if len(name) > 120 or len(values) > MAX_VALUES_PER_FIELD:
            raise ValueError("Некорректный набор полей")
        cleaned = []
        for value in values:
            text = str(value)
            if len(text) > MAX_VALUE_LENGTH:
                raise ValueError("Одно из полей слишком большое")
            if name == "content":
                text = str(sanitize_rich_html(text))
            cleaned.append(text)
        result[name] = cleaned
    return result


def _article_version(article):
    return article.updated_at.isoformat() if article and article.updated_at else None


def _decode_draft(raw):
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def _delete_draft(user_id, article_id=None, draft_token=None):
    try:
        config.redis.delete(_draft_key(user_id, article_id, draft_token))
    except Exception:
        logger.warning("Не удалось очистить автосохранённый черновик", exc_info=True)


def install_article_collaboration_hooks(app):
    @app.before_request
    def reject_stale_article_submit():
        if request.method != "POST" or request.endpoint != "admin.articles_edit":
            return None
        if session.get("user_id") is None:
            return None
        base_version = (request.form.get("base_updated_at") or "").strip()
        article_id = (request.view_args or {}).get("article_id")
        if not base_version or not article_id:
            return None
        from components.decorators import db as db_decorator
        article = db_decorator.db_session.get(Article, article_id)
        if article is not None and _article_version(article) != base_version:
            return jsonify({"error": "Статья уже изменена другим пользователем", "conflict": True}), 409
        return None

    @app.after_request
    def discard_draft_after_successful_manual_save(response):
        if request.method != "POST" or request.endpoint not in {"admin.articles_create", "admin.articles_edit"}:
            return response
        if not (300 <= response.status_code < 400):
            return response
        user_id = session.get("user_id")
        if not user_id:
            return response
        if request.endpoint == "admin.articles_edit":
            _delete_draft(user_id, article_id=(request.view_args or {}).get("article_id"))
        else:
            draft_token = request.form.get("draft_token")
            if draft_token:
                _delete_draft(user_id, draft_token=draft_token)
        return response


class ArticleAutosaveView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session):
        article_id = request.form.get("article_id", type=int)
        article = Article.get_by_id(db_session, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        try:
            key = _draft_key(current_user.id, article_id, request.form.get("draft_token"))
            fields = _serialize_form(request.form)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        version = _article_version(article)
        base_version = version
        try:
            existing = _decode_draft(config.redis.get(key))
            if existing and existing.get("base_updated_at"):
                base_version = existing["base_updated_at"]
            saved_at = datetime.utcnow().isoformat()
            config.redis.setex(key, DRAFT_TTL_SECONDS, json.dumps({"fields": fields, "saved_at": saved_at, "base_updated_at": base_version}, ensure_ascii=False))
        except Exception:
            logger.warning("Не удалось сохранить автосохранённый черновик", exc_info=True)
            return jsonify({"error": "Автосохранение временно недоступно"}), 503
        return jsonify({"saved": True, "saved_at": saved_at, "article_updated_at": version})

    @login_required
    @get_session
    def get(self, current_user, db_session):
        article_id = request.args.get("article_id", type=int)
        article = Article.get_by_id(db_session, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        version = _article_version(article)
        if request.args.get("version_only") == "1":
            return jsonify({"article_updated_at": version})
        try:
            key = _draft_key(current_user.id, article_id, request.args.get("draft_token"))
        except ValueError:
            return jsonify({"draft": None, "article_updated_at": version})
        try:
            draft = _decode_draft(config.redis.get(key))
        except Exception:
            logger.warning("Не удалось прочитать автосохранённый черновик", exc_info=True)
            return jsonify({"draft": None, "article_updated_at": version, "autosave_available": False})
        if not draft:
            return jsonify({"draft": None, "article_updated_at": version})
        recoverable = bool(draft.get("fields"))
        if article and article.updated_at and draft.get("saved_at"):
            try:
                recoverable = datetime.fromisoformat(draft["saved_at"]) > article.updated_at
            except (TypeError, ValueError):
                recoverable = False
        draft["recoverable"] = recoverable
        return jsonify({"draft": draft, "article_updated_at": version})

    @login_required
    def delete(self, current_user):
        article_id = request.args.get("article_id", type=int)
        try:
            key = _draft_key(current_user.id, article_id, request.args.get("draft_token"))
        except ValueError:
            return jsonify({"discarded": False}), 400
        try:
            config.redis.delete(key)
        except Exception:
            return jsonify({"error": "Автосохранение временно недоступно"}), 503
        return jsonify({"discarded": True})
