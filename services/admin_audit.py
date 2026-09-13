from __future__ import annotations

import logging
from datetime import datetime

from components.models.user_activity import UserActivity
from database import SessionFactory

logger = logging.getLogger(__name__)


def record_activity(*, user_id, username, action, entity_type=None, entity_id=None, description=None, changes=None, ip_address=None, db_session=None):
    owns_session = db_session is None
    db = db_session or SessionFactory()
    try:
        db.add(UserActivity(
            user_id=user_id,
            username=(username or "unknown")[:80],
            action=(action or "unknown")[:80],
            entity_type=(entity_type or "")[:50] or None,
            entity_id=entity_id,
            description=(description or "")[:4000] or None,
            changes=changes or {},
            ip_address=(ip_address or "")[:64] or None,
            created_at=datetime.utcnow(),
        ))
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.warning("Не удалось записать событие журнала действий", exc_info=True)
        return False
    finally:
        if owns_session:
            db.close()


def list_activity(db_session, *, page=1, per_page=50, user_id=None, action=None, entity_type=None):
    page = max(1, int(page))
    per_page = min(100, max(10, int(per_page)))
    query = db_session.query(UserActivity)
    if user_id:
        query = query.filter(UserActivity.user_id == user_id)
    if action:
        query = query.filter(UserActivity.action == action)
    if entity_type:
        query = query.filter(UserActivity.entity_type == entity_type)
    total = query.order_by(None).count()
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = query.order_by(UserActivity.created_at.desc(), UserActivity.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
    return rows, total, pages, page
