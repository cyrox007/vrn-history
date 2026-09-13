from __future__ import annotations

from typing import Any

from flask import has_request_context, request

from components.models.collaboration import UserActivity


def _client_ip() -> str | None:
    if not has_request_context():
        return None
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()[:64] or None
    return (request.remote_addr or "")[:64] or None


def record_activity(
    db_session,
    user,
    action: str,
    *,
    entity_type: str | None = None,
    entity_id: int | None = None,
    description: str | None = None,
    changes: dict[str, Any] | None = None,
) -> UserActivity:
    """Add an audit event to the caller's transaction.

    The caller decides when to commit. This keeps the audit row atomic with the
    mutation it describes: a rolled-back article edit must not remain in the log.
    """

    username = getattr(user, "username", None) or f"user-{getattr(user, 'id', 'unknown')}"
    activity = UserActivity(
        user_id=getattr(user, "id", None),
        actor_username=str(username)[:80],
        action=(action or "unknown")[:80],
        entity_type=(entity_type or None),
        entity_id=entity_id,
        description=description,
        changes=changes or None,
        ip_address=_client_ip(),
        user_agent=(request.headers.get("User-Agent", "")[:500] or None)
        if has_request_context()
        else None,
    )
    db_session.add(activity)
    return activity


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return compact before/after values only for fields that actually changed."""

    result: dict[str, dict[str, Any]] = {}
    for key in sorted(set(before) | set(after)):
        old = before.get(key)
        new = after.get(key)
        if old != new:
            result[key] = {"from": old, "to": new}
    return result
