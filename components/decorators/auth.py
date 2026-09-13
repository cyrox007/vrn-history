import functools
import logging

from flask import g, redirect, request, session, url_for

from components.models.user import User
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


def login_required(view):
    @functools.wraps(view)
    def wrapped_view(*args, **kwargs):
        user_id = session.get("user_id")
        if user_id is None:
            return _login_redirect()

        try:
            current_user = db_session.get(User, int(user_id))
        except (TypeError, ValueError):
            current_user = None

        if current_user is None:
            _clear_stale_presence(user_id)
            session.clear()
            return _login_redirect()

        identity = {
            "id": int(current_user.id),
            "username": str(current_user.username),
        }
        session.setdefault("username", identity["username"])
        g.current_user = current_user
        g.authenticated_user_identity = identity
        kwargs["current_user"] = current_user
        return view(*args, **kwargs)

    return wrapped_view


def admin_required(view):
    @login_required
    @functools.wraps(view)
    def wrapped_view(*args, current_user=None, **kwargs):
        if not current_user or not current_user.is_admin:
            return redirect(url_for("admin.dashboard"))
        kwargs["current_user"] = current_user
        return view(*args, **kwargs)

    return wrapped_view
