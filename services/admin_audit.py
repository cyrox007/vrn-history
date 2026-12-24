from __future__ import annotations

import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import g, has_request_context

from components.models.user_activity import UserActivity
from database import SessionFactory

logger = logging.getLogger(__name__)

# Исторический проект привязан к Воронежу, поэтому календарные границы фильтра
# журнала считаются по московскому времени. В БД timestamps остаются UTC-naive
# для обратной совместимости со старой таблицей user_activity.
AUDIT_TIMEZONE_NAME = "Europe/Moscow"
AUDIT_TIMEZONE = ZoneInfo(AUDIT_TIMEZONE_NAME)


def _utc_naive_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_date(value):
    if not value:
        return None
    if hasattr(value, "year") and not isinstance(value, str):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def activity_period_utc(date_from=None, date_to=None):
    """Return inclusive local-date range as UTC-naive [start, end) bounds."""
    start_day = _parse_date(date_from)
    end_day = _parse_date(date_to)
    if start_day and end_day and start_day > end_day:
        start_day, end_day = end_day, start_day

    start = None
    end = None
    if start_day:
        start = datetime.combine(start_day, time.min, tzinfo=AUDIT_TIMEZONE)
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    if end_day:
        end = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=AUDIT_TIMEZONE)
        end = end.astimezone(timezone.utc).replace(tzinfo=None)
    return start, end


def stage_activity(*, user_id, username, action, entity_type=None, entity_id=None, description=None, changes=None, ip_address=None, db_session):
    """Добавить событие в транзакцию вызывающего; не выполнять commit и не подавлять ошибки."""
    db_session.add(UserActivity(
        user_id=user_id,
        username=(username or "unknown")[:80],
        action=(action or "unknown")[:80],
        entity_type=(entity_type or "")[:50] or None,
        entity_id=entity_id,
        description=(description or "")[:4000] or None,
        changes=changes or {},
        ip_address=(ip_address or "")[:64] or None,
        created_at=_utc_naive_now(),
    ))


def stage_user_activity(db_session, *, actor_id, username, target_id, action,
                        description, changes=None, revoke=False, ip_address=None):
    """Фиксировать изменение аккаунта и отзыв прежних сеансов атомарно."""
    common = dict(db_session=db_session, user_id=actor_id, username=username,
                  entity_type="user", entity_id=target_id, ip_address=ip_address)
    stage_activity(**common, action=action, description=description, changes=changes)
    if revoke:
        stage_activity(**common, action="user.sessions.revoke",
                       description="Отзыв прежних сеансов", changes={"reason": action})


def record_activity(*, user_id, username, action, entity_type=None, entity_id=None, description=None, changes=None, ip_address=None, db_session=None):
    owns_session = db_session is None
    db = db_session or SessionFactory()
    # An audit commit must not unexpectedly expire ORM objects already loaded by
    # the caller's worker/request. This is especially important for background
    # jobs that close their Session immediately after recording the event.
    original_expire_on_commit = getattr(db, "expire_on_commit", None)
    if not owns_session and original_expire_on_commit is not None:
        db.expire_on_commit = False
    try:
        stage_activity(user_id=user_id, username=username, action=action,
                       entity_type=entity_type, entity_id=entity_id,
                       description=description, changes=changes,
                       ip_address=ip_address, db_session=db)
        db.commit()
        # Explicitly written events (for example article.restore) must not be
        # duplicated by the generic after_request fallback hook.
        if has_request_context():
            g.admin_audit_recorded = True
        return True
    except Exception:
        db.rollback()
        logger.warning("Не удалось записать событие журнала действий", exc_info=True)
        return False
    finally:
        if not owns_session and original_expire_on_commit is not None:
            db.expire_on_commit = original_expire_on_commit
        if owns_session:
            db.close()


def list_activity(
    db_session,
    *,
    page=1,
    per_page=50,
    user_id=None,
    action=None,
    entity_type=None,
    date_from=None,
    date_to=None,
):
    page = max(1, int(page))
    per_page = min(200, max(10, int(per_page)))
    query = db_session.query(UserActivity)
    if user_id:
        query = query.filter(UserActivity.user_id == user_id)
    if action:
        query = query.filter(UserActivity.action == action)
    if entity_type:
        query = query.filter(UserActivity.entity_type == entity_type)

    period_start, period_end = activity_period_utc(date_from, date_to)
    if period_start is not None:
        query = query.filter(UserActivity.created_at >= period_start)
    if period_end is not None:
        query = query.filter(UserActivity.created_at < period_end)

    total = query.order_by(None).count()
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = (
        query.order_by(UserActivity.created_at.desc(), UserActivity.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return rows, total, pages, page
