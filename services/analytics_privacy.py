"""Small non-identifying public analytics admission and payload contract."""
import json
import re
from time import time

from flask import current_app, request
from setting import config
from utils.seo import public_base_url

MAX_ANALYTICS_BODY = 512
MAX_DURATION = 1800
EVENT_TTL_SECONDS = 900
GLOBAL_PER_MINUTE = 600
ARTICLE_PER_MINUTE = 120
DEVICE_TYPES = frozenset(("desktop", "tablet", "mobile"))
_NONCE = re.compile(r"[0-9a-f]{32}")

# The global and per-article counters are fixed time buckets. Only accepted
# events allocate short-lived dedupe keys, never identifiers of readers.
_ADMIT = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[1]) then return 0 end
if tonumber(redis.call('GET', KEYS[3]) or '0') >= tonumber(ARGV[2]) then return 0 end
redis.call('SET', KEYS[1], '1', 'EX', ARGV[3])
local a=redis.call('INCR', KEYS[2])
if a==1 then redis.call('EXPIRE', KEYS[2], 120) end
local b=redis.call('INCR', KEYS[3])
if b==1 then redis.call('EXPIRE', KEYS[3], 120) end
return 1
"""


def enabled():
    return current_app.config.get("ANALYTICS_FIRST_PARTY_ENABLED", False) is True


def consented_same_origin():
    return (
        request.headers.get("Origin") == public_base_url()
        and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
        and request.headers.get("X-Analytics-Consent") == "first-party-v1"
        and request.headers.get("DNT") != "1"
        and request.headers.get("Sec-GPC") != "1"
    )


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate analytics field")
        result[key] = value
    return result


def validated_payload(raw):
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {
        "article_id", "duration", "scroll_depth", "device_type", "event_nonce"
    }:
        return None
    if (
        type(data["article_id"]) is not int or not 1 <= data["article_id"] <= 2147483647
        or type(data["duration"]) is not int or not 0 <= data["duration"] <= MAX_DURATION
        or type(data["scroll_depth"]) is not int or not 0 <= data["scroll_depth"] <= 100
        or not isinstance(data["device_type"], str) or data["device_type"] not in DEVICE_TYPES
        or not isinstance(data["event_nonce"], str) or not _NONCE.fullmatch(data["event_nonce"])
    ):
        return None
    return data


def admit(article_id, nonce):
    """Atomic short-lived event dedupe and capacity guard; fail closed on outage."""
    prefix = current_app.config.get("CACHE_KEY_PREFIX", config.CACHE_KEY_PREFIX) + ":analytics-a18:"
    minute = int(time() // 60)
    # No IP, UA, cookie, referrer, user or session keys.
    try:
        return bool(config.redis.eval(
            _ADMIT, 3,
            prefix + "event:" + nonce,
            prefix + "global:" + str(minute),
            prefix + "article:" + str(article_id) + ":" + str(minute),
            GLOBAL_PER_MINUTE, ARTICLE_PER_MINUTE, EVENT_TTL_SECONDS,
        ))
    except Exception:
        # Optional analytics must not block reading or fall back to unbounded writes.
        return False
