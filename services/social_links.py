"""Validate short public profile links, not arbitrary external URLs."""
import re
from flask import g

from components.models.social_links import DEFAULT_TELEGRAM, DEFAULT_VK, SocialLinks


# Only canonical public profile/channel addresses (no redirects, credentials,
# query parameters, URL-encoded characters, backslashes, or deep-link schemes).
_PATTERNS = {
    "telegram": re.compile(r"https://t\.me/[A-Za-z0-9_]+/?", re.ASCII),
    "vk": re.compile(r"https://vk\.com/[A-Za-z0-9_][A-Za-z0-9_.-]*/?", re.ASCII),
}
_LABELS = {"telegram": "Telegram", "vk": "ВКонтакте"}


def validate_social_url(platform, raw):
    value = raw.strip()
    if not value:
        return ""
    if (len(value) > 256 or not _PATTERNS[platform].fullmatch(value)
            or (platform == "vk" and value.rstrip("/").lower().endswith(".php"))):
        raise ValueError(f"{_LABELS[platform]}: укажите HTTPS-адрес публичной страницы без параметров.")
    return value


def public_social_links():
    """Read from the current public view's session; no additional connection/cache."""
    session = getattr(g, "request_db_session", None)
    if session is None:  # standalone template preview; public pages use get_session
        return {"telegram": DEFAULT_TELEGRAM, "vk": DEFAULT_VK}
    row = session.get(SocialLinks, 1)
    if row is None:
        return {"telegram": DEFAULT_TELEGRAM, "vk": DEFAULT_VK}
    result = {}
    for platform, value in (("telegram", row.telegram_url), ("vk", row.vk_url)):
        try:
            result[platform] = validate_social_url(platform, value)
        except ValueError:
            result[platform] = ""  # fail closed for an invalid externally modified row
    return result
