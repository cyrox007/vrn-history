import functools
import logging

from flask import abort, g, redirect, request, session, url_for

from components.models.user import User, EDITORIAL_ROLES
from database import db_session


logger = logging.getLogger(__name__)


def _login_redirect():
    next_url = request.full_path if request.query_string else request.path
    return redirect(url_for("auth.login", next=next_url))


def _clear_stale_presence(user_id):
    if not user_id:
        return
    try:
        from services.admin_live_state import delete_user_live_state

        delete_user_live_state(user_id)
    except Exception:
        # Authentication must never depend on Redis availability. Remaining
        # heartbeats expire automatically via their short TTL.
        logger.warning("Не удалось очистить live-state устаревшей сессии", exc_info=True)


def _session_user():
    """Проверка роли по актуальной записи, один раз в пределах запроса."""
    if hasattr(g, "_role_checked_user"):
        return g._role_checked_user
    user_id = session.get("user_id")
    current_user = None
    if user_id is not None:
        try:
            current_user = db_session.get(User, int(user_id), populate_existing=True)
        except (TypeError, ValueError):
            current_user = None

    # Старые подписанные cookie до миграции имеют версию 0; первое
    # изменение пароля, блокировки или роли отзывает и эти сессии.
    version = session.get("session_version", 0)
    if (current_user is None or not current_user.can_login or type(version) is not int
            or version != current_user.session_version):
        if user_id is not None:
            _clear_stale_presence(user_id)
            session.clear()
            db_session.close()
        g._role_checked_user = None
        return None

    identity = {"id": int(current_user.id), "username": str(current_user.username)}
    if session.get("username") != identity["username"]:
        session["username"] = identity["username"]
    g.current_user = current_user
    g.authenticated_user_identity = identity
    g._role_checked_user = current_user
    return current_user


def install_admin_role_guard(app):
    """Проверяем права прежде, чем редакторские hooks прочитают объект или захватят блокировку."""
    @app.before_request
    def guard():
        if (request.endpoint or "").startswith("admin."):
            current_user = _session_user()
            if current_user is None:
                g.admin_acl_denied = True
                return _login_redirect()
            if not current_user.has_access:
                g.admin_acl_denied = True
                return redirect(url_for("auth.change_password"))
            if current_user.role not in EDITORIAL_ROLES:
                g.admin_acl_denied = True
                abort(403)
            # Единственный источник требования admin — существующий декоратор
            # метода. Проверить его до остальных before_request hooks.
            view = app.view_functions.get(request.endpoint)
            method_name = "get" if request.method == "HEAD" else request.method.lower()
            method = getattr(getattr(view, "view_class", None), method_name, view)
            if getattr(method, "_admin_only", False) and not current_user.is_admin:
                g.admin_acl_denied = True
                return redirect(url_for("admin.dashboard"))
            # Отсечь недоступную статью до снимка истории, Redis и
            # collaboration-hook. Для администратора сохраняется прежний
            # контракт отсутствующей записи (redirect/404 в самом маршруте).
            article_id = (request.view_args or {}).get("article_id")
            if article_id is not None and not current_user.is_admin:
                from sqlalchemy import select
                from components.models.article import Article
                from services.historical_access import article_manageable
                if db_session.scalar(select(Article.id).where(
                        Article.id == article_id, article_manageable(current_user))) is None:
                    abort(404)
        return None

    @app.teardown_request
    def close_guard_session(_exception=None):
        # Некоторые hooks возвращают ответ до вызова обёртки get_session.
        if getattr(g, "_role_checked_user", None) is not None:
            db_session.close()


def login_required(view):
    @functools.wraps(view)
    def wrapped_view(*args, **kwargs):
        current_user = _session_user()
        if current_user is None:
            return _login_redirect()
        if not current_user.has_access:
            return redirect(url_for("auth.change_password"))
        kwargs["current_user"] = current_user
        return view(*args, **kwargs)
    return wrapped_view


def admin_required(view):
    @login_required
    @functools.wraps(view)
    def wrapped_view(*args, current_user=None, **kwargs):
        if not current_user or not current_user.is_admin:
            g.admin_acl_denied = True
            if current_user and current_user.role not in EDITORIAL_ROLES:
                abort(403)
            return redirect(url_for("admin.dashboard"))
        kwargs["current_user"] = current_user
        return view(*args, **kwargs)

    wrapped_view._admin_only = True
    return wrapped_view
