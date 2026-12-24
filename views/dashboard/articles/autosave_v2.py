import json
import logging
from datetime import datetime
from urllib.parse import urlencode

from flask import jsonify, redirect, request, session
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from services.historical_access import managed_article
from setting import config
from utils.html_sanitizer import sanitize_rich_html

logger = logging.getLogger(__name__)
DRAFT_TTL_SECONDS = 30 * 24 * 60 * 60
MAX_FIELD_COUNT = 220
MAX_VALUES_PER_FIELD = 200
MAX_VALUE_LENGTH = 2_000_000


def _draft_token(value):
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) < 8 or len(raw) > 80:
        raise ValueError("Некорректный идентификатор черновика")
    if any(not (ch.isalnum() or ch in "_-") for ch in raw):
        raise ValueError("Некорректный идентификатор черновика")
    return raw


def _draft_key(user_id, article_id=None, draft_token=None):
    """Return a draft key isolated by user, article and editor tab."""
    token = _draft_token(draft_token)
    if article_id:
        suffix = f":{token}" if token else ""
        return f"{config.CACHE_KEY_PREFIX}article-draft:{int(user_id)}:article:{int(article_id)}{suffix}"
    if not token:
        raise ValueError("Не указан идентификатор черновика")
    return f"{config.CACHE_KEY_PREFIX}article-draft:{int(user_id)}:new:{token}"


def _editor_user_id(value):
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Не указан пользователь редактора")
    try:
        user_id = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Некорректный пользователь редактора") from exc
    if user_id <= 0:
        raise ValueError("Некорректный пользователь редактора")
    return user_id


def _editor_identity_matches(current_user, value):
    try:
        return _editor_user_id(value) == int(current_user.id)
    except (TypeError, ValueError):
        return False


def _session_changed_response():
    return jsonify({
        "error": "Пользовательская сессия изменилась. Обновите страницу перед продолжением.",
        "conflict": True,
        "session_changed": True,
    }), 409


def _serialize_form(form):
    if len(form) > MAX_FIELD_COUNT:
        raise ValueError("Слишком много полей в черновике")
    result = {}
    for name, values in form.lists():
        if name in {"csrf_token", "article_id", "draft_token", "base_updated_at", "editor_user_id"}:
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


def _client_base_version(value):
    value = (value or "").strip()
    if not value:
        return None
    if len(value) > 80:
        raise ValueError("Некорректная версия статьи")
    try:
        datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Некорректная версия статьи") from exc
    return value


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


def _editor_identity_from_request():
    return request.form.get("editor_user_id") or request.args.get("editor_user_id")


def _redirect_with_editor_identity(user_id, **extra_args):
    args = request.args.to_dict(flat=False)
    args["editor_user_id"] = [str(int(user_id))]
    for key, value in extra_args.items():
        if value is not None:
            args[key] = [str(value)]
    target = request.path
    query = urlencode(args, doseq=True)
    return redirect(f"{target}?{query}" if query else target)


def install_article_collaboration_hooks(app):
    @app.before_request
    def protect_article_editor_version():
        endpoint = request.endpoint
        if endpoint not in {"admin.articles_create", "admin.articles_edit"}:
            return None
        session_user_id = session.get("user_id")
        if session_user_id is None:
            return None

        # Browser cookies are shared by all tabs. Canonicalize every editor
        # GET to the account for which that document is rendered. A no-JS form
        # posts to the same URL, so the query parameter protects it too.
        if request.method == "GET" and request.args.get("editor_user_id") != str(session_user_id):
            if endpoint == "admin.articles_create":
                return _redirect_with_editor_identity(session_user_id)

        if request.method == "POST":
            try:
                if _editor_user_id(_editor_identity_from_request()) != int(session_user_id):
                    return _session_changed_response()
            except (TypeError, ValueError):
                return _session_changed_response()

            if endpoint == "admin.articles_create":
                return None

        if endpoint != "admin.articles_edit":
            return None

        article_id = (request.view_args or {}).get("article_id")
        if not article_id:
            return None

        from components.decorators import db as db_decorator

        db = db_decorator.db_session

        if request.method == "GET":
            article = db.get(Article, article_id)
            if article is None:
                return None
            version = _article_version(article)
            expected_user = str(session_user_id)
            if (
                (version and request.args.get("edit_version") != version)
                or request.args.get("editor_user_id") != expected_user
            ):
                target = _redirect_with_editor_identity(
                    session_user_id,
                    edit_version=version,
                )
                db.close()
                return target
            return None

        if request.method != "POST":
            return None

        base_version = (
            request.form.get("base_updated_at")
            or request.args.get("edit_version")
            or ""
        ).strip()
        if not base_version:
            return jsonify({
                "error": "Не удалось определить версию статьи. Обновите страницу перед сохранением.",
                "conflict": True,
            }), 409

        # Lock the row for the complete edit request. The view uses the same
        # scoped SQLAlchemy session, so a second simultaneous save waits here
        # and then sees the version committed by the first request.
        article = (
            db.query(Article)
            .filter(Article.id == article_id)
            .with_for_update()
            .one_or_none()
        )
        if article is not None and _article_version(article) != base_version:
            db.rollback()
            db.close()
            return jsonify({
                "error": "Статья уже изменена в другой вкладке или другим пользователем",
                "conflict": True,
            }), 409
        if article is not None:
            # Association-only edits must also advance the version marker.
            article.updated_at = datetime.utcnow()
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
        draft_token = request.form.get("draft_token")
        if request.endpoint == "admin.articles_edit":
            _delete_draft(
                user_id,
                article_id=(request.view_args or {}).get("article_id"),
                draft_token=draft_token,
            )
        elif draft_token:
            _delete_draft(user_id, draft_token=draft_token)
        return response


class ArticleAutosaveView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session):
        if not _editor_identity_matches(current_user, request.form.get("editor_user_id")):
            return _session_changed_response()

        article_id = request.form.get("article_id", type=int)
        article = managed_article(db_session, current_user, article_id) if article_id else None
        if article_id and article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        try:
            key = _draft_key(current_user.id, article_id, request.form.get("draft_token"))
            fields = _serialize_form(request.form)
            submitted_base_version = _client_base_version(request.form.get("base_updated_at"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        version = _article_version(article)
        try:
            existing = _decode_draft(config.redis.get(key))
            base_version = (
                existing.get("base_updated_at")
                if existing and existing.get("base_updated_at")
                else submitted_base_version or version
            )
            saved_at = datetime.utcnow().isoformat()
            config.redis.setex(
                key,
                DRAFT_TTL_SECONDS,
                json.dumps(
                    {
                        "fields": fields,
                        "saved_at": saved_at,
                        "base_updated_at": base_version,
                    },
                    ensure_ascii=False,
                ),
            )
        except Exception:
            logger.warning("Не удалось сохранить автосохранённый черновик", exc_info=True)
            return jsonify({"error": "Автосохранение временно недоступно"}), 503
        return jsonify({"saved": True, "saved_at": saved_at, "article_updated_at": version})

    @login_required
    @get_session
    def get(self, current_user, db_session):
        if not _editor_identity_matches(current_user, request.args.get("editor_user_id")):
            return _session_changed_response()

        article_id = request.args.get("article_id", type=int)
        article = managed_article(db_session, current_user, article_id) if article_id else None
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

        # A stale draft is still valuable: it may contain work from another
        # tab that predates a successful save elsewhere. Never hide it merely
        # because the database version is newer; surface it for comparison and
        # rely on the version guard to prevent overwriting newer data.
        draft["recoverable"] = bool(draft.get("fields"))
        draft["stale"] = bool(
            article
            and draft.get("base_updated_at")
            and version
            and draft.get("base_updated_at") != version
        )
        return jsonify({"draft": draft, "article_updated_at": version})

    @login_required
    @get_session
    def delete(self, current_user, db_session):
        if not _editor_identity_matches(current_user, request.args.get("editor_user_id")):
            return _session_changed_response()

        article_id = request.args.get("article_id", type=int)
        if article_id and managed_article(db_session, current_user, article_id) is None:
            return jsonify({"error": "Статья не найдена"}), 404
        try:
            key = _draft_key(current_user.id, article_id, request.args.get("draft_token"))
        except ValueError:
            return jsonify({"discarded": False}), 400
        try:
            config.redis.delete(key)
        except Exception:
            return jsonify({"error": "Автосохранение временно недоступно"}), 503
        return jsonify({"discarded": True})
