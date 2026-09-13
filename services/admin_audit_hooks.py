from __future__ import annotations

from flask import g, request, session

from components.models.user import User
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


def _client_ip():
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",", 1)[0].strip()
    return forwarded or request.remote_addr


def _changes_for(endpoint):
    if endpoint in {"admin.articles_create", "admin.articles_edit"}:
        return {
            "title": (request.form.get("title") or "")[:255],
            "slug": (request.form.get("slug") or "")[:255],
            "status": (request.form.get("status") or "")[:50],
        }
    if endpoint in {"admin.categories_create", "admin.categories_edit"}:
        return {
            "name": (request.form.get("name") or "")[:255],
            "slug": (request.form.get("slug") or "")[:255],
        }
    return {}


def _actor_from_request():
    identity = getattr(g, "authenticated_user_identity", None)
    if identity:
        return {"id": int(identity["id"]), "username": str(identity["username"])}

    current_user = getattr(g, "current_user", None)
    if current_user is not None:
        try:
            return {"id": int(current_user.id), "username": str(current_user.username)}
        except Exception:
            pass

    user_id = session.get("user_id")
    if user_id is None:
        return None
    username = session.get("username")
    db = getattr(g, "request_db_session", None)
    if not username and db is not None:
        try:
            user = db.get(User, int(user_id))
            username = user.username if user else None
        except (TypeError, ValueError):
            username = None
    return {"id": int(user_id), "username": username or f"user-{user_id}"}


def install_admin_audit(app):
    @app.before_request
    def capture_admin_actor_for_audit():
        endpoint = request.endpoint or ""
        if request.method == "POST" and endpoint in _ACTIONS:
            actor = _actor_from_request()
            if actor:
                g.admin_audit_actor = actor
        return None

    @app.after_request
    def append_admin_audit_event(response):
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint not in _ACTIONS or response.status_code >= 400:
            return response
        if endpoint != "admin.reindex" and not (300 <= response.status_code < 400):
            return response

        actor = _actor_from_request() or getattr(g, "admin_audit_actor", None)
        if not actor:
            return response
        if endpoint == "auth.login":
            session["username"] = actor["username"]

        action, entity_type, id_arg, description = _ACTIONS[endpoint]
        entity_id = request.view_args.get(id_arg) if id_arg and request.view_args else None
        record_activity(
            user_id=actor["id"],
            username=actor["username"],
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            description=description,
            changes=_changes_for(endpoint),
            ip_address=_client_ip(),
            db_session=getattr(g, "request_db_session", None),
        )
        return response

    return app
