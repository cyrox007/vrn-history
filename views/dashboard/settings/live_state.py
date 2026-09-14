import logging

from flask import jsonify, request
from flask.views import MethodView

from components.decorators.auth import login_required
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


class AdminLiveStateView(MethodView):
    @login_required
    def get(self, current_user):
        return jsonify({
            "current_user_id": current_user.id,
            "items": list_live_state(),
        })

    @login_required
    def post(self, current_user):
        data = request.get_json(silent=True) or {}
        if not _same_rendered_user(current_user, data.get("editor_user_id")):
            return _session_changed_response()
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
            "items": list_live_state(),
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
