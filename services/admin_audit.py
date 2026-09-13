from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from setting import config

logger = logging.getLogger(__name__)

AUDIT_STREAM_KEY = f"{config.CACHE_KEY_PREFIX}admin-audit"
AUDIT_MAXLEN = 50000


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def record_activity(
    *,
    user_id: int | None,
    username: str,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    description: str | None = None,
    changes: dict | None = None,
) -> bool:
    """Append one meaningful authenticated action to the Redis audit stream.

    Audit failures are deliberately non-fatal: a temporary Redis outage must not
    roll back an article/category/user mutation that was already committed.
    """
    fields = {
        "user_id": "" if user_id is None else str(int(user_id)),
        "username": (username or "unknown")[:80],
        "action": (action or "unknown")[:80],
        "entity_type": (entity_type or "")[:50],
        "entity_id": "" if entity_id is None else str(int(entity_id)),
        "description": (description or "")[:1000],
        "changes": json.dumps(changes or {}, ensure_ascii=False, separators=(",", ":")),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        config.redis.xadd(
            AUDIT_STREAM_KEY,
            fields,
            maxlen=AUDIT_MAXLEN,
            approximate=True,
        )
        return True
    except Exception:
        logger.warning("Не удалось записать событие журнала действий", exc_info=True)
        return False


def list_activity(limit: int = 500) -> list[dict]:
    limit = min(2000, max(1, int(limit)))
    try:
        rows = config.redis.xrevrange(AUDIT_STREAM_KEY, count=limit)
    except Exception:
        logger.warning("Не удалось прочитать журнал действий", exc_info=True)
        return []

    result = []
    for stream_id, values in rows:
        decoded = {_decode(key): _decode(value) for key, value in values.items()}
        try:
            changes = json.loads(decoded.get("changes") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            changes = {}
        result.append(
            {
                "id": _decode(stream_id),
                "user_id": int(decoded["user_id"]) if decoded.get("user_id") else None,
                "username": decoded.get("username") or "unknown",
                "action": decoded.get("action") or "unknown",
                "entity_type": decoded.get("entity_type") or None,
                "entity_id": int(decoded["entity_id"]) if decoded.get("entity_id") else None,
                "description": decoded.get("description") or None,
                "changes": changes,
                "created_at": decoded.get("created_at"),
            }
        )
    return result
