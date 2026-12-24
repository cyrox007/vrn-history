import logging

from flask import jsonify, request
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from services.historical_access import article_manageable, managed_article
from sqlalchemy import select
from services.admin_live_state import delete_live_state, list_live_state, save_live_state

logger = logging.getLogger(__name__)


def _same_rendered_user(current_user, value):
    try:
        return int(value) == int(current_user.id)
    except (TypeError, ValueError):
        return False


def _session_changed_response():
    return jsonify({
        "error": "Пользовательская сессия изменилась. Обновите страницу.",
        "session_changed": True,
    }), 409


def _visible_items(db, actor):
    items = list_live_state()
    if actor.is_admin:
        return items
    # Редактор видит собственные вкладки и присутствие коллег при работе
    # над его статьями. Черновики других авторов и глобальные настройки
    # не попадают в ответ.
    article_ids = {row["resource_id"] for row in items
                   if row.get("resource_type") == "article"
                   and isinstance(row.get("resource_id"), int)}
    allowed = set(db.scalars(select(Article.id).where(
        Article.id.in_(article_ids), article_manageable(actor)))) if article_ids else set()
    return [row for row in items if (
        row.get("resource_id") in allowed if row.get("resource_type") == "article"
        else row.get("user_id") == actor.id)]


class AdminLiveStateView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        return jsonify({
            "current_user_id": current_user.id,
            "items": _visible_items(db_session, current_user),
        })

    @login_required
    @get_session
    def post(self, current_user, db_session):
        data = request.get_json(silent=True) or {}
        if not _same_rendered_user(current_user, data.get("editor_user_id")):
            return _session_changed_response()
        if data.get("resource_type") == "article":
            try:
                article_id = int(data.get("resource_id"))
            except (TypeError, ValueError):
                return jsonify({"error": "Некорректные данные активности"}), 400
            if managed_article(db_session, current_user, article_id) is None:
                return jsonify({"error": "Статья не найдена"}), 404
        try:
            save_live_state(
                current_user,
                data.get("tab_id"),
                data.get("path"),
                resource_type=data.get("resource_type"),
                resource_id=data.get("resource_id"),
                resource_title=data.get("resource_title"),
                visibility_state=data.get("visibility_state"),
                page_instance_id=data.get("page_instance_id"),
            )
        except (TypeError, ValueError):
            return jsonify({"error": "Некорректные данные активности"}), 400
        except Exception:
            logger.warning("Не удалось обновить состояние пользователя в админке", exc_info=True)
            return jsonify({"error": "Состояние активности временно недоступно"}), 503
        return jsonify({
            "current_user_id": current_user.id,
            "items": _visible_items(db_session, current_user),
        })

    @login_required
    def delete(self, current_user):
        data = request.get_json(silent=True) or {}
        if not _same_rendered_user(current_user, data.get("editor_user_id")):
            return _session_changed_response()
        try:
            delete_live_state(
                current_user.id,
                data.get("tab_id"),
                page_instance_id=data.get("page_instance_id"),
            )
        except (TypeError, ValueError):
            return jsonify({"error": "Некорректные данные активности"}), 400
        except Exception:
            logger.warning("Не удалось очистить состояние пользователя в админке", exc_info=True)
            return jsonify({"error": "Состояние активности временно недоступно"}), 503
        return jsonify({"deleted": True})
