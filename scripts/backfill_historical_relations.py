"""Project legacy ArticleRelation rows into the canonical HistoricalEntity graph.

Usage:
    python -m scripts.backfill_historical_relations --dry-run
    python -m scripts.backfill_historical_relations
"""
import argparse

from components.models import Article
from database import SessionFactory
from services.historical_relations import sync_article_entity_relations


def _load_batch(db, *, after_id, remaining, batch_size):
    size = batch_size if remaining is None else min(batch_size, remaining)
    if size <= 0:
        return []
    return (
        db.query(Article)
        .filter(Article.id > after_id, Article.status != "deleted")
        .order_by(Article.id.asc())
        .limit(size)
        .all()
    )


def run(limit=None, dry_run=False, batch_size=100):
    db = SessionFactory()
    scanned = 0
    relations = 0
    last_id = 0
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            articles = _load_batch(
                db,
                after_id=last_id,
                remaining=remaining,
                batch_size=batch_size,
            )
            if not articles:
                break

            for article in articles:
                relations += sync_article_entity_relations(db, article)
                scanned += 1
                last_id = article.id

            if remaining is not None:
                remaining -= len(articles)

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
