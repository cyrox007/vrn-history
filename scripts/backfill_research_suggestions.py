"""Пакетная очередь исследовательских вопросов. По умолчанию — план без записи.

    python -m scripts.backfill_research_suggestions --actor-id 42 --dry-run
    python -m scripts.backfill_research_suggestions --actor-id 42 --apply --limit 20
"""
import argparse
from collections import Counter
import json

from components.models import Article
from database import SessionFactory
from services.archive_research_review import archive_admin, plan_assertion_questions, refresh_assertion_questions
from services.historical_assertions import _locked_group
from services.legacy_footnotes import refresh_article_citation_suggestions
from services.relation_extraction import persist_relation_suggestions
from services.research_extraction import persist_article_suggestions


def _load_batch(db, *, after_id, article_id, remaining, batch_size, published_only=False, lock=False):
    """Конечная keyset-страница; не держим открытый серверный курсор при COMMIT."""
    query = db.query(Article).filter(Article.status == "published" if published_only else Article.status != "deleted")
    if article_id is not None:
        query = query.filter(Article.id == article_id)
    else:
        query = query.filter(Article.id > after_id)
    query = query.order_by(Article.id.asc())
    if lock:
        query = query.with_for_update().populate_existing()

    size = batch_size if remaining is None else min(batch_size, remaining)
    if size <= 0:
        return []
    return query.limit(size).all()


def run(article_id=None, limit=None, dry_run=True, batch_size=100, *, actor_id=None, archive=False, emit=print):
    if batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("Размер пакета и лимит должны быть положительными")
    if type(dry_run) is not bool:
        raise ValueError("Укажите явный логический режим dry_run")
    if archive and actor_id is None:
        raise PermissionError("Для обработки архива требуется действующий администратор")
    db = SessionFactory()
    scanned = 0
    created_or_current = 0
    last_id = 0
    remaining = limit
    archive_stats = Counter()
    outcomes = Counter()
    try:
        # Совместимость с прежним извлечением: без actor_id выполняется только
        # старый проход profile/event/relation. Полная архивная обработка А02.4
        # требует явного администратора; чужой автор не назначается оператором.
        if actor_id is not None:
            archive_admin(db, actor_id)
        while remaining is None or remaining > 0:
            if actor_id is not None:
                archive_admin(db, actor_id)
            articles = _load_batch(
                db, after_id=last_id, article_id=article_id, remaining=remaining,
                batch_size=batch_size, published_only=actor_id is not None, lock=not dry_run,
            )
            if not articles:
                break
            if actor_id is not None:
                archive_admin(db, actor_id)
            batch_messages = []
            locked_groups = None
            if actor_id is not None and not dry_run:
                locked_groups = {item[0] for article in articles for item in plan_assertion_questions(db, article)[0]}
                for group_id in sorted(locked_groups):
                    _locked_group(db, actor_id, group_id)
            for article in articles:
                rows = persist_article_suggestions(db, article, dry_run=dry_run, outcomes=outcomes)
                relation_rows = persist_relation_suggestions(db, article, dry_run=dry_run, outcomes=outcomes)
                scanned += 1
                created_or_current += len(rows) + len(relation_rows)
                last_id = max(last_id, article.id)

                if actor_id is not None:
                    citation_count = refresh_article_citation_suggestions(db, article, include_structured=True,
                        dry_run=dry_run, outcomes=outcomes)
                    assertion_count, diagnostics = refresh_assertion_questions(db, article, actor_id,
                        dry_run=dry_run, outcomes=outcomes, locked_groups=locked_groups)
                    created_or_current += citation_count + assertion_count
                    archive_stats.update({"citation_candidates": citation_count,
                                          "assertion_candidates": assertion_count})
                    archive_stats.update(diagnostics)
                    # Не печатаем исторический текст, пользовательские данные или
                    # источники; ID статьи нужен оператору для ручного уточнения.
                    if any(diagnostics.values()):
                        batch_messages.append(json.dumps({"article_id": article.id, "assertion_review": dict(diagnostics)},
                                                         ensure_ascii=False))

            if remaining is not None:
                remaining -= len(articles)
            if dry_run:
                db.rollback()
            else:
                db.commit()
                db.expire_all()
            for message in batch_messages:
                emit(message)
            emit(f"{'Проверено' if dry_run else 'Обработано'} статей: {scanned}; "
                 f"кандидатов и текущих предложений: {created_or_current}")
            if article_id is not None:
                break

        report = {}
        for kind in ("profile", "event", "relation", "citation", "assertion"):
            report[kind] = {state: outcomes[(kind, state)] for state in
                ("candidates", "created", "updated", "reopened", "unchanged", "deferred", "stale", "skipped", "conflicts", "invalid_context")}
            emit(f"{kind}: " + ", ".join(f"{key}={value}" for key, value in report[kind].items()))
        emit(json.dumps({"archive_review": dict(archive_stats), "mode": "dry-run" if dry_run else "apply",
                         "scanned": scanned, "outcomes": report}, ensure_ascii=False))
        return scanned, created_or_current
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description="Сформировать очередь проверки исторических сведений")
    parser.add_argument("--article-id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--archive", action="store_true", help="Полная обработка А02.4; требуется --actor-id")
    parser.add_argument("--actor-id", type=int, help="Администратор для полной обработки опубликованного архива А02.4")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="План без записи (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="Явно сформировать очередь на копии базы")
    args = parser.parse_args()
    scanned, suggestions = run(
        article_id=args.article_id, limit=args.limit, dry_run=not args.apply,
        batch_size=args.batch_size, actor_id=args.actor_id, archive=args.archive,
    )
    label = "проверка без сохранения" if not args.apply else "сохранено"
    print(f"Готово: {scanned} статей, {suggestions} кандидатов и текущих предложений ({label}).")


if __name__ == "__main__":
    main()
