"""Scan existing articles and create reviewable research suggestions.

Usage:
    python -m scripts.backfill_research_suggestions
    python -m scripts.backfill_research_suggestions --limit 100 --dry-run
    python -m scripts.backfill_research_suggestions --article-id 42
"""
import argparse

from components.models import Article, ResearchSuggestion  # noqa: F401
from database import SessionFactory
from services.research_extraction import persist_article_suggestions


def _load_batch(db, *, after_id, article_id, remaining, batch_size):
    """Load one finite page without keeping a server-side cursor open.

    PostgreSQL invalidates a named/server-side cursor when the surrounding
    transaction is committed. The backfill intentionally commits every batch,
    therefore ``yield_per()`` cannot be used here. Keyset pagination by Article.id
    lets every batch finish its SELECT before the commit and also avoids OFFSET
    becoming slower as the corpus grows.
    """
    query = db.query(Article).filter(Article.status != "deleted")
    if article_id is not None:
        query = query.filter(Article.id == article_id)
    else:
        query = query.filter(Article.id > after_id)
    query = query.order_by(Article.id.asc())

    size = batch_size if remaining is None else min(batch_size, remaining)
    if size <= 0:
        return []
    return query.limit(size).all()


def run(article_id=None, limit=None, dry_run=False, batch_size=100):
    db = SessionFactory()
    scanned = 0
    created_or_current = 0
    last_id = 0
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            articles = _load_batch(
                db,
                after_id=last_id,
                article_id=article_id,
                remaining=remaining,
                batch_size=batch_size,
            )
            if not articles:
                break

            for article in articles:
                rows = persist_article_suggestions(db, article)
                scanned += 1
                created_or_current += len(rows)
                last_id = max(last_id, article.id)

            if remaining is not None:
                remaining -= len(articles)

            if dry_run:
                # Keep one rollback-able transaction, but still report progress.
                print(
                    f"Проверено статей: {scanned}; "
                    f"актуальных предложений: {created_or_current}"
                )
            else:
                # The SELECT for this page has already been fully materialized,
                # so committing cannot invalidate iteration over the next page.
                db.commit()
                db.expire_all()
                print(
                    f"Обработано статей: {scanned}; "
                    f"актуальных предложений: {created_or_current}"
                )

            if article_id is not None:
                break

        if dry_run:
            db.rollback()
        return scanned, created_or_current
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description="Распознать исторические факты в существующих статьях")
    parser.add_argument("--article-id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    scanned, suggestions = run(
        article_id=args.article_id,
        limit=args.limit,
        dry_run=args.dry_run,
        batch_size=max(1, args.batch_size),
    )
    mode = "проверка без сохранения" if args.dry_run else "сохранено"
    print(f"Готово: {scanned} статей, {suggestions} актуальных предложений ({mode}).")


if __name__ == "__main__":
    main()
