import json
import logging
from datetime import datetime, timezone

from setting import config

logger = logging.getLogger(__name__)
LIVE_TTL_SECONDS = 180
LIVE_PREFIX = f"{config.CACHE_KEY_PREFIX}admin-live:"


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _display_name(user):
    data = user.user_data or {}
    name = " ".join(part for part in (data.get("firstname"), data.get("surname")) if part)
    return name or user.username


def _tab_id(value):
    tab = "".join(ch for ch in (value or "") if ch.isalnum() or ch in "_-")[:80]
    if len(tab) < 8:
        raise ValueError("Некорректный идентификатор вкладки")
    return tab


def _live_key(user_id, tab_id):
    return f"{LIVE_PREFIX}{int(user_id)}:{_tab_id(tab_id)}"


def save_live_state(
    user,
    tab_id,
    path,
    resource_type=None,
    resource_id=None,
    resource_title=None,
    visibility_state=None,
):
    tab = _tab_id(tab_id)
    payload = {
        "user_id": int(user.id),
        "username": user.username,
        "display_name": _display_name(user),
        "tab_id": tab,
        "path": (path or "")[:500],
        "resource_type": (resource_type or "")[:40] or None,
        "resource_id": int(resource_id) if resource_id else None,
        "resource_title": (resource_title or "")[:255] or None,
        "visibility_state": visibility_state if visibility_state in {"visible", "hidden"} else None,
        "last_seen": datetime.now(timezone.utc).isoformat(),
    }
    config.redis.setex(_live_key(user.id, tab), LIVE_TTL_SECONDS, json.dumps(payload, ensure_ascii=False))
    return payload


def delete_live_state(user_id, tab_id):
    return bool(config.redis.delete(_live_key(user_id, tab_id)))


def delete_user_live_state(user_id):
    """Remove every open-page heartbeat for a user without touching drafts."""
    keys = [
        _decode(key)
        for key in config.redis.scan_iter(match=f"{LIVE_PREFIX}{int(user_id)}:*", count=200)
    ]
    if not keys:
        return 0
    return int(config.redis.delete(*keys) or 0)


def list_live_state():
    rows = []
    try:
        for key in config.redis.scan_iter(match=f"{LIVE_PREFIX}*", count=200):
            raw = config.redis.get(_decode(key))
            if not raw:
                continue
            try:
                rows.append(json.loads(_decode(raw)))
            except (TypeError, ValueError):
                continue
    except Exception:
        logger.warning("Не удалось получить список активных пользователей", exc_info=True)
        return []
    rows.sort(key=lambda item: item.get("last_seen") or "", reverse=True)
    return rows
