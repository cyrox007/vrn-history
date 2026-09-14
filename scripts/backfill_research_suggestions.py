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


def run(article_id=None, limit=None, dry_run=False, batch_size=100):
    db = SessionFactory()
    scanned = 0
    created_or_current = 0
    try:
        query = db.query(Article).filter(Article.status != "deleted").order_by(Article.id.asc())
        if article_id is not None:
            query = query.filter(Article.id == article_id)
        if limit is not None:
            query = query.limit(limit)

        for article in query.yield_per(batch_size):
            rows = persist_article_suggestions(db, article)
            scanned += 1
            created_or_current += len(rows)
            if not dry_run and scanned % batch_size == 0:
                db.commit()
                print(f"Обработано статей: {scanned}; актуальных предложений: {created_or_current}")

        if dry_run:
            db.rollback()
        else:
            db.commit()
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
