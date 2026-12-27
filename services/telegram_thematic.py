"""Provider-independent binding contract; no bot/API endpoint or transport."""
from datetime import datetime, timedelta
from hashlib import sha256
import re
import secrets
from sqlalchemy import select
from components.models import ThematicEmailPreference as Preference
from services.thematic_notifications import _user, _preference, _suppress


def _current_preference(db, owner):
    user=_user(db,owner)
    if not user or not user.has_access:raise PermissionError("Войдите в кабинет")
    pref=_preference(db,owner)
    if pref is None:
        pref=Preference(owner_id=owner);db.add(pref);db.flush()
    return pref


def issue_link_code(db, owner):
    """Return a single-use 5-minute code only to the authenticated owner."""
    pref=_current_preference(db,owner)
    now=datetime.utcnow()
    if pref.telegram_binding:
        raise ValueError("Сначала отключите прежнюю привязку")
    if pref.telegram_challenge and pref.telegram_challenge_expires and pref.telegram_challenge_expires>now:
        raise ValueError("Действующий код уже выдан. Дождитесь окончания срока или отмените привязку.")
    code=secrets.token_urlsafe(24)
    pref.telegram_challenge=sha256(code.encode()).hexdigest()
    pref.telegram_challenge_expires=now+timedelta(minutes=5)
    db.flush()
    return code


def confirm_link_from_verified_adapter(db, code, recipient_binding):
    """Only for a future trusted, authenticated private-chat adapter.

    No HTTP route or real adapter exists. A random opaque 256-bit binding,
    NOT a supplied Telegram chat_id, identifies a verified recipient in that
    adapter's own protected mapping. This module cannot send anything.
    """
    if not isinstance(code,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}",code):
        raise ValueError("Код недействителен")
    if not isinstance(recipient_binding,str) or not re.fullmatch(r"[a-f0-9]{64}",recipient_binding):
        raise ValueError("Непроверенный получатель")
    digest=sha256(code.encode()).hexdigest()
    owner=db.scalar(select(Preference.owner_id).where(Preference.telegram_challenge==digest))
    if owner is None:raise ValueError("Код недействителен")
    pref=_current_preference(db,owner)
    if (pref.telegram_challenge!=digest or pref.telegram_binding or not pref.telegram_challenge_expires
            or pref.telegram_challenge_expires<=datetime.utcnow()):
        raise ValueError("Код недействителен или просрочен")
    if db.scalar(select(Preference.owner_id).where(Preference.telegram_binding==recipient_binding)) is not None:
        raise ValueError("Получатель уже привязан")
    pref.telegram_binding=recipient_binding
    pref.telegram_challenge=None;pref.telegram_challenge_expires=None
    pref.telegram_enabled=False
    db.flush()
    return owner


def configure_telegram(db,owner,enabled,*,unlink=False):
    if type(enabled) is not bool:raise ValueError("Некорректная настройка")
    pref=_current_preference(db,owner)
    if enabled:
        if not pref.telegram_binding:raise ValueError("Требуется подтверждённая привязка получателя")
        if not pref.telegram_enabled:
            now=datetime.utcnow()
            pref.telegram_enabled=True;pref.telegram_enabled_at=now
            pref.telegram_cursor_at=now;pref.telegram_cursor_id=0;pref.telegram_checked_at=None
    else:
        pref.telegram_enabled=False
        _suppress(db,owner,"telegram")
        if unlink:
            pref.telegram_binding=None;pref.telegram_challenge=None;pref.telegram_challenge_expires=None
    db.flush()
    return pref
