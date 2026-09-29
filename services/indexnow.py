"""Best-effort IndexNow notifications for canonical public URLs."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import requests

from setting import config


logger = logging.getLogger(__name__)


def indexnow_key_url() -> str | None:
    """Return the canonical verification URL when IndexNow is enabled."""
    if not config.INDEXNOW_KEY:
        return None
    return f"{config.PUBLIC_BASE_URL.rstrip('/')}/{config.INDEXNOW_KEY}.txt"


def notify_indexnow(urls) -> int | None:
    """Notify Yandex about changed canonical URLs without breaking editorial saves.

    IndexNow is an indexing hint, not part of the article transaction. Network
    failures and non-success responses are logged and deliberately do not raise
    back into the admin save flow.
    """
    if not config.INDEXNOW_KEY:
        return None

    public = urlsplit(config.PUBLIC_BASE_URL)
    allowed_host = public.netloc.casefold()
    normalized = []
    seen = set()

    for value in urls or ():
        value = str(value or "").strip()
        if not value or value in seen:
            continue
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.casefold() != allowed_host:
            logger.warning("Skipping non-canonical IndexNow URL: %s", value)
            continue
        seen.add(value)
        normalized.append(value)

    if not normalized:
        return None

    payload = {
        "host": public.netloc,
        "key": config.INDEXNOW_KEY,
        "keyLocation": indexnow_key_url(),
        "urlList": normalized[:10000],
    }
    try:
        response = requests.post(
            config.INDEXNOW_ENDPOINT,
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=config.INDEXNOW_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.warning("IndexNow notification failed: %s", exc)
        return None

    if response.status_code not in {200, 202}:
        logger.warning(
            "IndexNow returned HTTP %s for %d URL(s)",
            response.status_code,
            len(normalized),
        )
    else:
        logger.info(
            "IndexNow accepted %d URL(s) with HTTP %s",
            len(normalized),
            response.status_code,
        )
    return response.status_code
