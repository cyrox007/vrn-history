"""Find missing/corrupt article previews and replace them with safe generated covers.

Usage:
    python -m scripts.repair_article_previews --dry-run
    python -m scripts.repair_article_previews
    python -m scripts.repair_article_previews --article-id 42
"""
import argparse

from components.models import Article
from database import SessionFactory
from utils.image_processor import generate_article_preview, preview_image_is_valid


def run(article_id=None, limit=None, dry_run=False, batch_size=100):
    db = SessionFactory()
    checked = 0
    broken = 0
    repaired = 0
    last_id = 0
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            query = db.query(Article).filter(
                Article.status != "deleted",
                Article.preview_image.isnot(None),
                Article.preview_image != "",
            )
            if article_id is not None:
                query = query.filter(Article.id == article_id)
            else:
                query = query.filter(Article.id > last_id)
            query = query.order_by(Article.id.asc())

            size = batch_size if remaining is None else min(batch_size, remaining)
            if size <= 0:
                break
            articles = query.limit(size).all()
            if not articles:
                break

            for article in articles:
                checked += 1
                last_id = max(last_id, article.id)
                if preview_image_is_valid(article.preview_image):
                    continue
                broken += 1
                print(
                    f"Битое превью: article_id={article.id}, "
                    f"title={article.title!r}, file={article.preview_image!r}"
                )
                if not dry_run:
                    article.preview_image = generate_article_preview(article.title)
                    repaired += 1

            if remaining is not None:
                remaining -= len(articles)

            if dry_run:
                # No database or filesystem changes are made in dry-run mode.
                pass
            else:
                db.commit()
                db.expire_all()

            if article_id is not None:
                break

        if dry_run:
            db.rollback()
        return checked, broken, repaired
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(
        description="Проверить и восстановить отсутствующие/повреждённые превью статей"
    )
    parser.add_argument("--article-id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    checked, broken, repaired = run(
        article_id=args.article_id,
        limit=args.limit,
        dry_run=args.dry_run,
        batch_size=max(1, args.batch_size),
    )
    if args.dry_run:
        print(f"Проверено: {checked}; битых/отсутствующих: {broken}; изменений нет.")
    else:
        print(f"Проверено: {checked}; найдено битых: {broken}; восстановлено: {repaired}.")


if __name__ == "__main__":
    main()
