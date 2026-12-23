"""Fill absent covers for published articles with the editor's generator."""

import argparse
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from sqlalchemy import or_, select, update

from components.models import Article
from database import SessionFactory, engine
from setting import config
from utils.image_processor import generate_article_preview


def _target():
    return [engine.url.host, engine.url.port, engine.url.database, str(Path(config.UPLOAD_FOLDER).resolve())]


def _write_line(file, entry):
    file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    file.flush()
    os.fsync(file.fileno())


def _read(file, kind):
    with file.open(encoding="utf-8") as source:
        header = json.loads(source.readline())
        if header != {"kind": kind, "target": _target()}:
            raise ValueError("Файл предназначен для другого действия, БД или каталога изображений.")
        return [json.loads(line) for line in source]


def plan(path, limit=None):
    query = select(Article.id, Article.preview_image).where(
        Article.status == "published",
        or_(Article.preview_image.is_(None), Article.preview_image == ""),
    ).order_by(Article.id).limit(limit)
    with SessionFactory() as db, path.open("x", encoding="utf-8") as output:
        output.write(json.dumps({"kind": "plan", "target": _target()}) + "\n")
        count = 0
        for article_id, previous in db.execute(query):
            output.write(json.dumps({"id": article_id, "previous": previous}) + "\n")
            count += 1
    return count


def _set_preview(db, article_id, expected, filename, *, title=None):
    # This maintenance write must not move an article in publication ordering.
    statement = update(Article).where(Article.id == article_id, Article.preview_image == expected)
    if title is not None:
        statement = statement.where(Article.status == "published", Article.title == title)
    result = db.execute(statement.values(preview_image=filename, updated_at=Article.updated_at))
    return result.rowcount


def apply(plan_path, journal_path):
    entries = _read(plan_path, "plan")
    changed = 0
    with journal_path.open("x", encoding="utf-8") as journal:
        _write_line(journal, {"kind": "journal", "target": _target()})
        for entry in entries:
            if entry["previous"] not in (None, ""):
                raise ValueError("План содержит статью с существующим превью.")
            with SessionFactory.begin() as db:
                article = db.get(Article, entry["id"])
                if article is None or article.status != "published" or article.preview_image != entry["previous"]:
                    continue
                filename = f"backfill-{uuid4().hex}.webp"
                _write_line(journal, {**entry, "generated": filename})
                generate_article_preview(article.title, filename=filename)
                changed += _set_preview(db, article.id, entry["previous"], filename, title=article.title)
    return changed


def restore(journal_path):
    entries = _read(journal_path, "journal")
    changed = 0
    for entry in entries:
        filename = entry["generated"]
        if not re.fullmatch(r"backfill-[a-f0-9]{32}\.webp", filename) or entry["previous"] not in (None, ""):
            raise ValueError("Некорректная запись журнала восстановления.")
        with SessionFactory.begin() as db:
            changed += _set_preview(db, entry["id"], filename, entry["previous"])
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    dry_run = commands.add_parser("dry-run")
    dry_run.add_argument("plan", type=Path)
    dry_run.add_argument("--limit", type=int)
    apply_command = commands.add_parser("apply")
    apply_command.add_argument("plan", type=Path)
    apply_command.add_argument("journal", type=Path)
    rollback = commands.add_parser("restore")
    rollback.add_argument("journal", type=Path)
    args = parser.parse_args()
    if args.action == "dry-run":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit должен быть положительным")
        print(f"В плане: {plan(args.plan, args.limit)}")
    elif args.action == "apply":
        print(f"Создано: {apply(args.plan, args.journal)}")
    else:
        print(f"Восстановлено: {restore(args.journal)}")


if __name__ == "__main__":
    main()
