import json
import logging
from datetime import datetime, timezone

from setting import config

logger = logging.getLogger(__name__)
LIVE_TTL_SECONDS = 75
LIVE_PREFIX = f"{config.CACHE_KEY_PREFIX}admin-live:"


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _display_name(user):
    data = user.user_data or {}
    name = " ".join(part for part in (data.get("firstname"), data.get("surname")) if part)
    return name or user.username


def save_live_state(user, tab_id, path, resource_type=None, resource_id=None, resource_title=None):
    tab = "".join(ch for ch in (tab_id or "") if ch.isalnum() or ch in "_-")[:80]
    if len(tab) < 8:
        raise ValueError("Некорректный идентификатор вкладки")
    payload = {
        "user_id": int(user.id),
        "username": user.username,
        "display_name": _display_name(user),
        "tab_id": tab,
        "path": (path or "")[:500],
        "resource_type": (resource_type or "")[:40] or None,
        "resource_id": int(resource_id) if resource_id else None,
        "resource_title": (resource_title or "")[:255] or None,
        "last_seen": datetime.now(timezone.utc).isoformat(),
    }
    config.redis.setex(f"{LIVE_PREFIX}{user.id}:{tab}", LIVE_TTL_SECONDS, json.dumps(payload, ensure_ascii=False))
    return payload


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
