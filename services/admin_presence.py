from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict

from setting import config

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 75
PRESENCE_HEARTBEAT_SECONDS = 20
_TAB_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")
_INDEX_KEY = f"{config.CACHE_KEY_PREFIX}admin-presence:index"
_KEY_PREFIX = f"{config.CACHE_KEY_PREFIX}admin-presence:session:"


def normalize_tab_id(value: str | None) -> str:
    value = (value or "").strip()
    if not _TAB_ID_RE.match(value):
        raise ValueError("Некорректный идентификатор вкладки")
    return value


def _presence_key(user_id: int, tab_id: str) -> str:
    return f"{_KEY_PREFIX}{int(user_id)}:{tab_id}"


def _display_name(user) -> str:
    data = getattr(user, "user_data", None) or {}
    parts = [data.get("firstname"), data.get("surname")]
    full_name = " ".join(part.strip() for part in parts if part and part.strip())
    return full_name or getattr(user, "username", f"Пользователь {getattr(user, 'id', '')}")


def touch_presence(
    user,
    tab_id: str,
    *,
    page: str,
    path: str,
    article_id: int | None = None,
    article_title: str | None = None,
) -> None:
    """Refresh one browser tab's short-lived presence record.

    Presence is deliberately best-effort. Redis downtime must never make the
    administrative panel unavailable.
    """

    try:
        tab_id = normalize_tab_id(tab_id)
        now = int(time.time())
        expires_at = now + PRESENCE_TTL_SECONDS
        key = _presence_key(user.id, tab_id)
        payload = {
            "user_id": int(user.id),
            "username": getattr(user, "username", ""),
            "display_name": _display_name(user),
            "tab_id": tab_id,
            "page": (page or "admin")[:80],
            "path": (path or "")[:500],
            "article_id": int(article_id) if article_id is not None else None,
            "article_title": (article_title or "")[:255] or None,
            "seen_at": now,
            "expires_at": expires_at,
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        pipe = config.redis.pipeline()
        pipe.setex(key, PRESENCE_TTL_SECONDS, encoded)
        pipe.zadd(_INDEX_KEY, {key: expires_at})
        pipe.zremrangebyscore(_INDEX_KEY, "-inf", now)
        pipe.execute()
    except Exception:
        logger.warning("Не удалось обновить присутствие администратора", exc_info=True)


def clear_presence(user_id: int, tab_id: str | None = None) -> None:
    try:
        if tab_id:
            tab_id = normalize_tab_id(tab_id)
            key = _presence_key(user_id, tab_id)
            pipe = config.redis.pipeline()
            pipe.delete(key)
            pipe.zrem(_INDEX_KEY, key)
            pipe.execute()
            return

        pattern = f"{_KEY_PREFIX}{int(user_id)}:*"
        keys = list(config.redis.scan_iter(match=pattern, count=100))
        if not keys:
            return
        pipe = config.redis.pipeline()
        pipe.delete(*keys)
        pipe.zrem(_INDEX_KEY, *keys)
        pipe.execute()
    except Exception:
        logger.warning("Не удалось очистить presence пользователя %s", user_id, exc_info=True)


def list_presence() -> list[dict]:
    try:
        now = int(time.time())
        config.redis.zremrangebyscore(_INDEX_KEY, "-inf", now)
        raw_keys = config.redis.zrangebyscore(_INDEX_KEY, now + 1, "+inf")
        if not raw_keys:
            return []
        values = config.redis.mget(raw_keys)
        result = []
        stale = []
        for raw_key, raw_value in zip(raw_keys, values):
            if not raw_value:
                stale.append(raw_key)
                continue
            try:
                if isinstance(raw_value, bytes):
                    raw_value = raw_value.decode("utf-8")
                item = json.loads(raw_value)
                if int(item.get("expires_at") or 0) > now:
                    result.append(item)
            except (TypeError, ValueError, json.JSONDecodeError):
                stale.append(raw_key)
        if stale:
            config.redis.zrem(_INDEX_KEY, *stale)
        result.sort(key=lambda item: (item.get("display_name") or "", -(item.get("seen_at") or 0)))
        return result
    except Exception:
        logger.warning("Не удалось прочитать присутствие администраторов", exc_info=True)
        return []


def summarize_presence(items: list[dict], visible_article_ids=None) -> dict:
    visible = {int(value) for value in (visible_article_ids or []) if str(value).isdigit()}
    unique_users: dict[int, dict] = {}
    article_users: dict[int, dict[int, dict]] = defaultdict(dict)

    for item in items:
        user_id = int(item.get("user_id") or 0)
        if not user_id:
            continue
        previous = unique_users.get(user_id)
        if previous is None or (item.get("seen_at") or 0) > (previous.get("seen_at") or 0):
            unique_users[user_id] = item

        article_id = item.get("article_id")
        if article_id is None:
            continue
        article_id = int(article_id)
        if visible and article_id not in visible:
            continue
        previous_article = article_users[article_id].get(user_id)
        if previous_article is None or (item.get("seen_at") or 0) > (previous_article.get("seen_at") or 0):
            article_users[article_id][user_id] = item

    return {
        "online_count": len(unique_users),
        "users": list(unique_users.values()),
        "articles": {
            str(article_id): list(users.values())
            for article_id, users in article_users.items()
        },
        "heartbeat_seconds": PRESENCE_HEARTBEAT_SECONDS,
        "ttl_seconds": PRESENCE_TTL_SECONDS,
    }
