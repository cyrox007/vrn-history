"""Read-only aggregate retention preview. Never delete or display historical records."""
import argparse
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select

from components.models.article import ArticleView
from database import SessionFactory


def preview(db, days, *, now=None):
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("Retention preview days must be between 1 and 365")
    cutoff = (now or datetime.now(timezone.utc).replace(tzinfo=None)) - timedelta(days=days)
    p = ArticleView
    identifying = or_(*(field.is_not(None) for field in (
        p.ip_address, p.user_agent, p.referrer, p.session_id,
        p.country, p.city, p.browser, p.os
    )))
    total = db.scalar(select(func.count(p.id)).where(p.viewed_at < cutoff))
    legacy_with_fields = db.scalar(select(func.count(p.id)).where(p.viewed_at < cutoff, identifying))
    return {"days": days, "cutoff_utc": cutoff.isoformat(), "rows_before_cutoff": total,
            "rows_with_legacy_fields": legacy_with_fields,
            "rows_without_legacy_fields": total - legacy_with_fields,
            "mode": "preview_only", "deleted": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=90, choices=range(1, 366), metavar="1..365")
    args = parser.parse_args()
    with SessionFactory() as db:
        print(json.dumps(preview(db, args.days), ensure_ascii=False))
        db.rollback()


if __name__ == "__main__":
    main()
