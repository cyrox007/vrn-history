import json
import logging
from datetime import datetime

from flask import jsonify, request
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
        if name in {"csrf_token", "article_id", "draft_token"}:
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


def _redis_error(message):
    logger.warning(message, exc_info=True)
    return jsonify({"error": "Автосохранение временно недоступно"}), 503


def _article_version(article):
    return article.updated_at.isoformat() if article and article.updated_at else None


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

        saved_at = datetime.utcnow().isoformat()
        version = _article_version(article)
        draft = {
            "fields": fields,
            "saved_at": saved_at,
            "base_updated_at": version,
        }
        try:
            config.redis.setex(key, DRAFT_TTL_SECONDS, json.dumps(draft, ensure_ascii=False))
        except Exception:
            return _redis_error("Не удалось сохранить черновик статьи в Redis")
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
            raw = config.redis.get(key)
        except Exception:
            return _redis_error("Не удалось прочитать черновик статьи из Redis")
        if not raw:
            return jsonify({"draft": None, "article_updated_at": version})
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            draft = json.loads(raw)
        except (UnicodeDecodeError, TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Повреждённый автосохранённый черновик удалён")
            try:
                config.redis.delete(key)
            except Exception:
                pass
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
            return _redis_error("Не удалось удалить автосохранённый черновик")
        return jsonify({"discarded": True})
