from __future__ import annotations

from flask import g, request, session

from components.models.user import User
from services.admin_audit import record_activity
from setting import config


_ACTIONS = {
    "auth.login": ("login", "session", None, "Вход в учётную запись"),
    "auth.logout": ("logout", "session", None, "Выход из учётной записи"),
    "admin.articles_create": ("article.create", "article", None, "Создание статьи"),
    "admin.articles_edit": ("article.update", "article", "article_id", "Изменение статьи"),
    "admin.articles_delete": ("article.delete", "article", "article_id", "Удаление статьи"),
    "admin.categories_create": ("category.create", "category", None, "Создание раздела"),
    "admin.categories_edit": ("category.update", "category", "category_id", "Изменение раздела"),
    "admin.categories_delete": ("category.delete", "category", "category_id", "Удаление раздела"),
    "admin.user_edit": ("user.update", "user", "user_id", "Изменение профиля пользователя"),
    "admin.user_change_password": ("user.password", "user", "user_id", "Изменение пароля пользователя"),
    "admin.user_delete": ("user.block", "user", "user_id", "Блокировка пользователя"),
    "admin.user_block": ("user.block", "user", "user_id", "Блокировка пользователя"),
    "admin.user_unblock": ("user.unblock", "user", "user_id", "Разблокировка пользователя"),
    "auth.change_password": ("user.password", "user", None, "Смена собственного пароля"),
    "admin.social_links": ("settings.social_links", "settings", None, "Изменение ссылок социальных сетей"),
    "admin.citation_settings": ("settings.citation", "settings", None, "Изменение шаблона цитирования"),
    "admin.reindex": ("search.reindex", "search", None, "Запуск переиндексации поиска"),
    "admin.article_revision_restore": ("article.restore", "article", "article_id", "Восстановление версии статьи"),
    "admin.article_research_suggestions_refresh": (
        "research.suggestions.refresh",
        "article",
        "article_id",
        "Повторный анализ статьи и обновление исследовательских предложений",
    ),
}

# Эти запросы либо ничего не меняют, либо являются частыми техническими
# heartbeat/autosave операциями. Они не должны превращать постоянный журнал в шум.
_SILENT_ENDPOINTS = {
    "admin.article_autosave",
    "admin.live_state",
    "admin.user_identity_check", "admin.user_identity_check_edit",  # Только предварительное чтение
    "admin.article_research_suggestions",  # анализ несохранённого текста без записи в БД
    "admin.reindex_progress",
    "admin.debug.db",
}
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Перенаправление после формы не различает commit, отказ и повтор без изменений.
# Для жизненного цикла аккаунта подтверждение приходит из обработчика после commit.
_COMMIT_REQUIRED_ENDPOINTS = {
    "admin.user_edit", "admin.citation_settings", "admin.social_links", "admin.article_revision_restore",
}
# Эти операции записывают собственное событие в общей транзакции.
_ATOMIC_ENDPOINTS = {
    "admin.user_create", "admin.user_account", "admin.user_change_password",
    "admin.user_delete", "admin.user_block", "admin.user_unblock",
    "auth.change_password", "auth.register",
    "admin.archive_sources", "admin.archive_source_pages", "admin.archive_ocr", "admin.archive_ocr_proposal",
    "admin.dictionary_entry", "admin.article_dictionary", "admin.geography_observation", "admin.system_mail",
}


def _client_ip():
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",", 1)[0].strip()
    return forwarded or request.remote_addr


def _changes_for(endpoint):
    common = {
        "method": request.method,
        "endpoint": endpoint,
        "path": request.path,
    }
    if endpoint in {"admin.articles_create", "admin.articles_edit"}:
        common.update({
            "title": (request.form.get("title") or "")[:255],
            "slug": (request.form.get("slug") or "")[:255],
            "status": (request.form.get("status") or "")[:50],
            "category_id": (request.form.get("category_id") or "")[:32],
            "profile_kind": (request.form.get("profile_kind") or "")[:32],
            "preview_uploaded": bool(request.files.get("preview")),
            "preview_removed": bool(request.form.get("remove_preview")),
            "preview_generated": bool(getattr(g, "preview_generated", False)),
        })
    elif endpoint in {"admin.categories_create", "admin.categories_edit"}:
        common.update({
            "name": (request.form.get("name") or "")[:255],
            "slug": (request.form.get("slug") or "")[:255],
            "parent_id": (request.form.get("parent_id") or "")[:32],
        })
    elif endpoint == "admin.article_research_suggestion_review":
        common["decision"] = ((request.get_json(silent=True) or {}).get("action") or "")[:80]
    elif endpoint == "admin.article_revision_restore":
        common["revision_id"] = (request.view_args or {}).get("revision_id")
    return common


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
    try:
        return {"id": int(user_id), "username": username or f"user-{user_id}"}
    except (TypeError, ValueError):
        return None


def _is_admin_mutation(endpoint):
    if (request.method not in _MUTATING_METHODS or endpoint in _SILENT_ENDPOINTS
            or endpoint in _ATOMIC_ENDPOINTS):
        return False
    if endpoint in _ACTIONS or endpoint == "admin.article_research_suggestion_review":
        return True
    return request.path.startswith(config.ADMIN_ROUTE_PREFIX.rstrip("/") + "/")


def _event_for_request(endpoint):
    if endpoint == "admin.article_research_suggestion_review":
        decision = ((request.get_json(silent=True) or {}).get("action") or "").strip()
        if decision == "accept_event":
            return (
                "research.suggestion.accept_event",
                "research_suggestion",
                "suggestion_id",
                "Подтверждение распознанного исторического события",
            )
        if decision == "accept_relation":
            return (
                "research.suggestion.accept_relation",
                "research_suggestion",
                "suggestion_id",
                "Подтверждение распознанной исторической связи",
            )
        if decision == "reject":
            return (
                "research.suggestion.reject",
                "research_suggestion",
                "suggestion_id",
                "Отклонение исследовательского предложения",
            )
        return (
            "research.suggestion.review",
            "research_suggestion",
            "suggestion_id",
            "Проверка исследовательского предложения",
        )

    known = _ACTIONS.get(endpoint)
    if known:
        return known

    # Safety net for future admin functions: any successful state-changing
    # endpoint is still visible in the journal even before a friendly label is added.
    view_args = request.view_args or {}
    if "article_id" in view_args:
        entity_type, id_arg = "article", "article_id"
    elif "category_id" in view_args:
        entity_type, id_arg = "category", "category_id"
    elif "user_id" in view_args:
        entity_type, id_arg = "user", "user_id"
    else:
        entity_type, id_arg = "admin", None
    return (
        "admin.mutation",
        entity_type,
        id_arg,
        f"Административное действие: {request.method} {endpoint or request.path}",
    )


def install_admin_audit(app):
    @app.before_request
    def capture_admin_actor_for_audit():
        endpoint = request.endpoint or ""
        if _is_admin_mutation(endpoint):
            actor = _actor_from_request()
            if actor:
                g.admin_audit_actor = actor
        return None

    @app.after_request
    def append_admin_audit_event(response):
        endpoint = request.endpoint or ""
        if (getattr(g, "admin_acl_denied", False)
                or not _is_admin_mutation(endpoint) or response.status_code >= 400):
            return response
        if endpoint in _COMMIT_REQUIRED_ENDPOINTS and not getattr(g, "admin_audit_committed", False):
            return response
        if getattr(g, "admin_audit_recorded", False):
            return response

        actor = _actor_from_request() or getattr(g, "admin_audit_actor", None)
        if not actor:
            return response

        action, entity_type, id_arg, description = _event_for_request(endpoint)
        entity_id = request.view_args.get(id_arg) if id_arg and request.view_args else None
        changes = _changes_for(endpoint)
        changes["status_code"] = response.status_code
        record_activity(
            user_id=actor["id"],
            username=actor["username"],
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            description=description,
            changes=changes,
            ip_address=_client_ip(),
            db_session=getattr(g, "request_db_session", None),
        )
        return response

    return app
