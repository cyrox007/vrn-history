from __future__ import annotations

from flask import g, request, session

from components.models.user import User
from database import db_session
from services.admin_audit import record_activity


_ACTIONS = {
    "auth.login": ("login", "session", None, "Вход в административную панель"),
    "auth.logout": ("logout", "session", None, "Выход из административной панели"),
    "admin.articles_create": ("article.create", "article", None, "Создание статьи"),
    "admin.articles_edit": ("article.update", "article", "article_id", "Изменение статьи"),
    "admin.articles_delete": ("article.delete", "article", "article_id", "Удаление статьи"),
    "admin.categories_create": ("category.create", "category", None, "Создание раздела"),
    "admin.categories_edit": ("category.update", "category", "category_id", "Изменение раздела"),
    "admin.categories_delete": ("category.delete", "category", "category_id", "Удаление раздела"),
    "admin.user_edit": ("user.update", "user", "user_id", "Изменение профиля пользователя"),
    "admin.user_change_password": ("user.password", "user", "user_id", "Изменение пароля пользователя"),
    "admin.user_delete": ("user.delete", "user", "user_id", "Удаление пользователя"),
    "admin.reindex": ("search.reindex", "search", None, "Запуск переиндексации поиска"),
}

_SKIP_ENDPOINTS = {
    "admin.article_autosave",
    "admin.reindex_progress",
}


def _load_actor(user_id):
    if not user_id:
        return None
    try:
        user = db_session.get(User, int(user_id))
        if user is None:
            return None
        return {"id": user.id, "username": user.username}
    except (TypeError, ValueError, Exception):
        return None
    finally:
        db_session.remove()


def install_admin_audit(app):
    """Attach a lightweight journal to successful authenticated mutations."""

    @app.before_request
    def capture_admin_actor_for_audit():
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint not in _ACTIONS:
            return None
        actor = _load_actor(session.get("user_id"))
        if actor:
            g.admin_audit_actor = actor
        return None

    @app.after_request
    def append_admin_audit_event(response):
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint in _SKIP_ENDPOINTS or endpoint not in _ACTIONS:
            return response
        if response.status_code >= 400:
            return response
        # Mutating HTML routes use a redirect on success. The reindex endpoint is
        # JSON and legitimately returns 200/409; 409 is filtered above.
        if endpoint != "admin.reindex" and not (300 <= response.status_code < 400):
            return response

        actor = getattr(g, "admin_audit_actor", None)
        if endpoint == "auth.login" and not actor:
            actor = _load_actor(session.get("user_id"))
        if not actor:
            return response

        action, entity_type, id_arg, description = _ACTIONS[endpoint]
        entity_id = request.view_args.get(id_arg) if id_arg and request.view_args else None
        record_activity(
            user_id=actor["id"],
            username=actor["username"],
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            description=description,
        )
        return response

    return app
