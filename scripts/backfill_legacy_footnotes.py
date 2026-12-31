"""Explicit validation/apply/rollback on a database copy; no write by default."""
import argparse
from collections import Counter
import json
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import configure_mappers, selectinload

from components.models import Article
from components.models.source import ArticleCitation
from database import SessionFactory
from services.legacy_footnotes import process_article, rollback_article


def run(db, *, apply=False, rollback=None, article_id=None, limit=None, batch_size=50, emit=print):
    if (apply and rollback) or batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("Invalid backfill arguments")
    run_id = uuid4() if apply else rollback
    emit(json.dumps({"mode": "rollback" if rollback else "apply" if apply else "dry-run",
                     "run_id": str(run_id) if run_id else None}, ensure_ascii=False))
    total = Counter()
    formats = Counter()
    structured = Counter()
    cursor = 0
    catalog, source_stats = {}, {}
    while limit is None or total["articles"] < limit:
        remaining = batch_size if limit is None else min(batch_size, limit - total["articles"])
        stmt = select(Article).where(Article.id > cursor)
        if not rollback:
            stmt = stmt.where(Article.status == "published")
        if article_id is not None:
            stmt = stmt.where(Article.id == article_id)
        stmt = stmt.options(selectinload(Article.citations).selectinload(ArticleCitation.source))
        stmt = stmt.order_by(Article.id).limit(remaining)
        if apply or rollback:
            stmt = stmt.with_for_update()
        records = db.scalars(stmt).all()
        if not records:
            db.rollback()
            break
        batch = []
        for article in records:
            cursor = article.id
            total["articles"] += 1
            if rollback:
                status = rollback_article(db, article, run_id)
                if status != "untouched":
                    total[status] += 1
                    batch.append({"article_id": article.id, "rollback": status})
                continue
            row = process_article(db, article, run_id=run_id, catalog=catalog, source_stats=source_stats)
            total["links"] += row["linked"]
            structured["structured_sources"] += row["structured_sources"]
            structured["structured_links"] += row["structured_links"]
            total["review_cases"] += row["review_cases"]
            total["manual_articles"] += bool(row["review_cases"])
            formats.update(row["review_formats"])
            if row["linked"] or row["review_cases"]:
                batch.append(row)
        if apply or rollback:
            db.commit()
        else:
            db.rollback()
        for row in batch:
            emit(json.dumps(row, ensure_ascii=False))
    if not rollback:
        for key in ("articles", "links", "review_cases", "manual_articles"):
            total[key] += 0
    summary = {"total": dict(total), "review_formats": dict(formats)}
    if not rollback:
        summary["structured"] = {key: structured[key] for key in ("structured_sources", "structured_links")}
        summary["sources"] = {kind: sum(value == kind for value in source_stats.values())
                              for kind in ("created", "reused")}
    emit(json.dumps(summary, ensure_ascii=False))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Default; never write")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", type=UUID, metavar="RUN_ID")
    parser.add_argument("--article-id", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch-size", type=int, default=50)
    args = parser.parse_args()
    # The standalone process has no prior ORM query to initialize dynamic backrefs.
    configure_mappers()
    with SessionFactory() as db:
        summary = run(db, apply=args.apply, rollback=args.rollback, article_id=args.article_id,
                      limit=args.limit, batch_size=args.batch_size,
                      emit=lambda line: print(line, flush=True))
    return 1 if summary["total"].get("conflict") else 0


if __name__ == "__main__":
    raise SystemExit(main())
