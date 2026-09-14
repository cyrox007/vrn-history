"""Project legacy ArticleRelation rows into the canonical HistoricalEntity graph.

Usage:
    python -m scripts.backfill_historical_relations --dry-run
    python -m scripts.backfill_historical_relations
"""
import argparse

from database import SessionFactory
from services.historical_relations import backfill_historical_relations


def run(limit=None, dry_run=False, batch_size=100):
    db = SessionFactory()
    scanned = 0
    relations = 0
    last_id = 0
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            size = batch_size if remaining is None else min(batch_size, remaining)
            count, projected = backfill_historical_relations(
                db,
                after_article_id=last_id,
                limit=size,
            )
            if not count:
                break

            # The helper processes an ordered page. Resolve the next keyset edge
            # from the same article query after the page has been materialized.
            ids = [
                value
                for (value,) in db.query(__import__("components.models", fromlist=["Article"]).Article.id)
                .filter(
                    __import__("components.models", fromlist=["Article"]).Article.id > last_id,
                    __import__("components.models", fromlist=["Article"]).Article.status != "deleted",
                )
                .order_by(__import__("components.models", fromlist=["Article"]).Article.id.asc())
                .limit(size)
                .all()
            ]
            if ids:
                last_id = ids[-1]
            scanned += count
            relations += projected
            if remaining is not None:
                remaining -= count

            if dry_run:
                print(f"Проверено статей: {scanned}; связей: {relations}")
            else:
                db.commit()
                db.expire_all()
                print(f"Обработано статей: {scanned}; связей: {relations}")

        if dry_run:
            db.rollback()
        return scanned, relations
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description="Перенести связи статей в граф исторических сущностей")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    scanned, relations = run(
        limit=args.limit,
        dry_run=args.dry_run,
        batch_size=max(1, args.batch_size),
    )
    mode = "проверка без сохранения" if args.dry_run else "сохранено"
    print(f"Готово: {scanned} статей, {relations} связей ({mode}).")


if __name__ == "__main__":
    main()
