"""А02.4: план, пакетная очередь, повтор и сохранность опубликованного архива."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from components.models import (Article, ArticleCitation, ArticleRevision, AssertionDecision,
    ResearchSource, ResearchSuggestion, ArticleSource, HistoricalEntity, HistoricalAssertion, User)
from services.archive_research_review import plan_assertion_questions, refresh_assertion_questions
from services.historical_assertions import create_group, create_assertion, add_evidence, link_alternatives
from services.research_review import question_stats, resolve_question, register_assertion_question
from scripts import backfill_research_suggestions as batch
import test_historical_assertions as fixtures


def make_conflict(db, actor, article, entity, source, fact, fragment, *, linked=True):
    group = create_group(db, actor, entity, "other", fact)
    a = create_assertion(db, actor, group.id, value_kind="text", value_text="Версия А",
                         origin_article_id=article)
    b = create_assertion(db, actor, group.id, value_kind="text", value_text="Версия Б",
                         origin_article_id=article)
    if linked:
        citation = ArticleCitation(article_id=article, source_id=source, quote=fragment)
        db.add(citation)
        db.flush()
        add_evidence(db, actor, a.id, source_id=source, article_citation_id=citation.id,
                     character="supports", quote=fragment)
    link_alternatives(db, actor, a.id, b.id, "contradiction", note="Явное решение редактора")
    return group.id, b.id


class ArchiveResearchReviewTests(unittest.TestCase):
    setUp = fixtures.HistoricalAssertionsTests.setUp
    tearDown = fixtures.HistoricalAssertionsTests.tearDown
    user = fixtures.HistoricalAssertionsTests.user

    def execute_batch(self, actor, **kwargs):
        messages = []
        with patch.object(batch, "SessionFactory", side_effect=lambda: Session(self.engine)):
            result = batch.run(actor_id=actor, emit=messages.append, **kwargs)
        return result, messages

    def test_safe_defaults_and_actor(self):
        admin, editor = self.admin.id, self.editor.id
        self.article.content = "<p>Родился в 1862 году. Ссылка [12]</p>"
        self.db.commit()
        statements = []
        def trace(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(self.engine, "before_cursor_execute", trace)
        try:
            with patch.object(batch, "SessionFactory", side_effect=lambda: Session(self.engine)):
                batch.run()
                batch.run(dry_run=True)
                for args in (["backfill"], ["backfill", "--dry-run"]):
                    with patch("sys.argv", args):
                        batch.main()
                with patch("sys.argv", ["backfill", "--apply", "--dry-run"]), self.assertRaises(SystemExit):
                    batch.main()
                for actor in (None, 999999, editor):
                    with self.assertRaises(PermissionError):
                        batch.run(archive=True, actor_id=actor)
                batch.run(archive=True, actor_id=admin)
        finally:
            event.remove(self.engine, "before_cursor_execute", trace)
        self.assertFalse(any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s in statements))
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        self.db.rollback()
        with patch.object(batch, "SessionFactory", side_effect=lambda: Session(self.engine)):
            batch.run(dry_run=False)
        self.assertGreater(self.db.query(ResearchSuggestion).count(), 0)
        self.assertEqual(self.db.query(ResearchSuggestion).filter_by(suggestion_type="citation").count(), 0)

    def test_forecast_legacy_stale_and_deferred(self):
        admin, article = self.admin.id, self.article.id
        self.article.content = "<p>Родился в 1862 году. Ссылка [12]</p>"
        self.db.commit()
        self.execute_batch(admin, dry_run=False)
        citation = self.db.query(ResearchSuggestion).filter_by(suggestion_type="citation").one()
        resolve_question(self.db, admin, citation.id, expected_version=citation.version,
            action="defer", reason="Отложено")
        self.db.commit()
        _, planned = self.execute_batch(admin)
        _, applied = self.execute_batch(admin, dry_run=False)
        self.assertEqual(json.loads(planned[-1])["outcomes"], json.loads(applied[-1])["outcomes"])
        self.assertEqual(json.loads(planned[-1])["outcomes"]["citation"]["deferred"], 1)
        self.db.expire_all()
        self.db.get(Article, article).content = "<p>Новый текст</p>"
        self.db.commit()
        _, planned = self.execute_batch(admin)
        _, applied = self.execute_batch(admin, dry_run=False)
        outcomes = json.loads(planned[-1])["outcomes"]
        self.assertEqual(outcomes, json.loads(applied[-1])["outcomes"])
        self.assertGreater(sum(outcomes[k]["stale"] for k in ("profile", "event")), 0)
        self.assertEqual(outcomes["citation"]["deferred"], 1)

    def test_exact_quote_required_and_manual_context_preserved(self):
        editor, article, entity, source = self.editor.id, self.article.id, self.entity.id, self.source.id
        fragment = "Точная цитата"
        self.article.content = "<p>Точная <em>цитата</em></p>"
        group, alternative_id = make_conflict(self.db, editor, article, entity, source, "exact", fragment)
        self.db.commit()
        citation = self.db.query(ArticleCitation).filter_by(quote=fragment).one()
        self.assertEqual(len(plan_assertion_questions(self.db, self.article)[0]), 1)
        for quote in ("", "  ", None, "Другой текст"):
            citation.quote = quote
            self.db.flush()
            candidates, diagnostics = plan_assertion_questions(self.db, self.article)
            self.assertEqual(candidates, [])
            self.assertTrue(sum(diagnostics.values()))
        citation.quote = fragment
        self.db.flush()
        self.assertEqual(len(plan_assertion_questions(self.db, self.article)[0]), 1)
        other_source = self.db.query(ResearchSource).filter(ResearchSource.id != source).first()
        citation.source_id = other_source.id
        self.db.flush()
        self.assertEqual(plan_assertion_questions(self.db, self.article)[0], [])
        citation.source_id = source
        other_article = Article(title="Другая", slug="other-exact", status="published",
                                author_id=editor, content="<p>Точная цитата</p>")
        self.db.add(other_article)
        self.db.flush()
        citation.article_id = other_article.id
        self.db.flush()
        self.assertEqual(plan_assertion_questions(self.db, self.article)[0], [])
        citation.article_id = article
        self.db.flush()
        self.article.content = "<p>Точная цитата</p><p>Точная цитата</p>"
        self.db.flush()
        self.assertEqual(plan_assertion_questions(self.db, self.article)[0], [])
        self.article.content = "<p>Точная <em>цитата</em></p>"
        self.db.flush()
        second_citation = ArticleCitation(article_id=article, source_id=source, quote="Дополнительный текст")
        self.db.add(second_citation)
        self.db.flush()
        self.article.content = "<p>Точная <em>цитата</em></p><p>Дополнительный текст</p>"
        add_evidence(self.db, editor, alternative_id, source_id=source, character="supports",
            quote="Дополнительный текст", article_citation_id=second_citation.id)
        self.db.flush()
        self.assertEqual(plan_assertion_questions(self.db, self.article)[0], [])
        row = register_assertion_question(self.db, editor, article_id=article, group_id=group,
            fragment=fragment, reason="Контекст редактора")
        citation.quote = None
        self.db.flush()
        candidates, _ = plan_assertion_questions(self.db, self.article)
        self.assertEqual(candidates[0][2], "Контекст редактора")
        payload = json.loads(row.payload_json)
        payload["locator"] = {"key": "stale"}
        row.payload_json = json.dumps(payload)
        self.db.flush()
        self.assertEqual(plan_assertion_questions(self.db, self.article)[0], [])

    def test_archive_plan_repeat_material_and_dashboard(self):
        admin, editor, article, entity, source = (self.admin.id, self.editor.id, self.article.id,
                                                    self.entity.id, self.source.id)
        self.article.content = "<p id='one'>Дата 1862 или 1863</p><p><em>Место</em> А или Б</p><p>Повтор</p><p>Повтор</p>"
        first, target = make_conflict(self.db, editor, article, entity, source, "first", "Дата 1862 или 1863")
        second, _ = make_conflict(self.db, editor, article, entity, source, "second", "Место А или Б")
        duplicate, _ = make_conflict(self.db, editor, article, entity, source, "duplicate", "Повтор")
        missing, _ = make_conflict(self.db, editor, article, entity, source, "missing", None, linked=False)
        self.db.add(Article(title="Черновик", slug="draft", content="<p>Ссылка [12]</p>", status="draft",
                            author_id=editor))
        self.db.commit()
        original = self.db.get(Article, article)
        snapshot = (original.content, original.updated_at, original.created_at, original.author_id, original.slug)
        self.db.rollback()

        statements = []
        def trace(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(self.engine, "before_cursor_execute", trace)
        try:
            result, messages = self.execute_batch(admin, dry_run=True, batch_size=1)
        finally:
            event.remove(self.engine, "before_cursor_execute", trace)
        self.assertEqual(result[0], 1)
        self.assertFalse(any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s in statements))
        diagnostics = json.loads(messages[-1])["archive_review"]
        self.assertEqual(diagnostics["assertion_candidates"], 2)
        self.assertEqual(diagnostics["ambiguous_or_missing_location"], 1)
        self.assertEqual(diagnostics["missing_fragment"], 1)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        self.db.rollback()
        with self.assertRaises(PermissionError):
            self.execute_batch(editor, dry_run=False)
        _, applied = self.execute_batch(admin, dry_run=False, batch_size=1)
        self.assertEqual(json.loads(messages[-1])["outcomes"], json.loads(applied[-1])["outcomes"])
        rows = self.db.scalars(select(ResearchSuggestion).order_by(ResearchSuggestion.id)).all()
        self.assertEqual({row.assertion_group_id for row in rows}, {first, second})
        first_row = next(row for row in rows if row.assertion_group_id == first)
        other_row = next(row for row in rows if row.assertion_group_id == second)
        first_id, second_id = first_row.id, other_row.id
        resolve_question(self.db, editor, first_id, expected_version=first_row.version, action="reject",
                         reason="Сопоставление отклонено")
        self.db.commit()
        _, planned = self.execute_batch(admin)
        _, applied = self.execute_batch(admin, dry_run=False)
        self.assertEqual(json.loads(planned[-1])["outcomes"], json.loads(applied[-1])["outcomes"])
        self.assertEqual(json.loads(planned[-1])["outcomes"]["assertion"]["unchanged"], 2)
        self.db.expire_all()
        saved = self.db.get(ResearchSuggestion, first_id)
        self.assertEqual(saved.status, "rejected")
        self.assertEqual(len(saved.decision_history), 1)
        self.assertEqual(self.db.get(ResearchSuggestion, second_id).status, "pending")
        self.assertEqual(question_stats(self.db, editor)["research_questions"], 1)
        # На дашборде работают агрегаты существующей очереди, а не парсинг HTML.
        with (patch("services.research_extraction.extract_research_suggestions", side_effect=AssertionError),
              patch("services.archive_research_review.plan_assertion_questions", side_effect=AssertionError)):
            stats = Article.content_quality_stats(self.db, editor)
            self.assertEqual(stats["research_articles"], 1)
            self.assertEqual(stats["research_questions"], 1)
            problems = Article.get_problematic_articles(self.db, editor, research_limit=1)
            self.assertEqual([row.id for row in problems["research"]], [article])
            self.assertIn(article, [row.id for row in problems["no_preview"]])
        add_evidence(self.db, editor, target, source_id=source, character="refutes", quote="Новое свидетельство")
        self.db.commit()
        _, planned = self.execute_batch(admin)
        _, applied = self.execute_batch(admin, dry_run=False)
        self.assertEqual(json.loads(planned[-1])["outcomes"], json.loads(applied[-1])["outcomes"])
        self.assertEqual(json.loads(planned[-1])["outcomes"]["assertion"]["reopened"], 1)
        self.db.expire_all()
        row = self.db.get(ResearchSuggestion, first_id)
        self.assertEqual(row.status, "pending")
        self.assertEqual([item["action"] for item in row.decision_history], ["reject", "new_evidence"])
        self.assertEqual(question_stats(self.db, editor)["research_questions"], 2)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 2)
        self.assertEqual(self.db.query(AssertionDecision).count(), 0)
        self.assertEqual(self.db.query(ArticleRevision).count(), 0)
        after = self.db.get(Article, article)
        self.assertEqual((after.content, after.updated_at, after.created_at, after.author_id, after.slug), snapshot)

    def test_structured_citation_is_only_a_question(self):
        admin, article = self.admin.id, self.article.id
        self.db.add(ArticleSource(article_id=article, title="Неполная библиография", position=9))
        self.db.commit()
        self.execute_batch(admin, dry_run=True)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        self.db.rollback()
        self.execute_batch(admin, dry_run=False)
        row = self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type == "citation"))
        self.assertIsNotNone(row)
        self.assertEqual(row.target_key, "structured-incomplete")
        self.assertEqual(row.status, "pending")
        self.assertEqual(self.db.query(ArticleCitation).count(), 2)
        self.assertEqual(self.db.query(ResearchSource).count(), 2)
        self.assertEqual(self.db.query(ArticleSource).count(), 1)
        self.assertEqual(self.db.query(ArticleRevision).count(), 0)

    def test_citation_queue_pagination_and_batch_rollback(self):
        admin, editor, other, article_id = self.admin.id, self.editor.id, self.other.id, self.article.id
        self.article.content = "<p>Неоднозначная ссылка [12]</p>"
        article2 = Article(title="Вторая статья", slug="second-archive", content="<p>Ссылка [13]</p>",
                           status="published", author_id=other)
        self.db.add(article2)
        self.db.flush()
        second_id = article2.id
        html = {article_id: self.article.content, second_id: article2.content}
        self.db.commit()
        def fail_second(db, article, actor, **kwargs):
            if article.id == second_id:
                raise RuntimeError("Искусственный сбой внутри пакета")
            return refresh_assertion_questions(db, article, actor, **kwargs)
        with patch.object(batch, "refresh_assertion_questions", side_effect=fail_second), self.assertRaises(RuntimeError):
            self.execute_batch(admin, dry_run=False, batch_size=2)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        self.db.rollback()
        result, _ = self.execute_batch(admin, dry_run=False, batch_size=1)
        self.assertEqual(result[0], 2)
        self.assertEqual(question_stats(self.db, admin)["research_articles"], 2)
        self.assertEqual(question_stats(self.db, editor)["research_articles"], 1)
        self.assertEqual(question_stats(self.db, other)["research_articles"], 1)
        page1 = Article.get_problematic_articles(self.db, admin, research_limit=1)["research"]
        page2 = Article.get_problematic_articles(self.db, admin, research_offset=1, research_limit=1)["research"]
        self.assertEqual({page1[0].id, page2[0].id}, {article_id, second_id})
        self.assertEqual(self.db.query(ArticleRevision).count(), 0)
        for key, content in html.items():
            self.assertEqual(self.db.get(Article, key).content, content)
        self.db.rollback()
        self.execute_batch(admin, dry_run=False, batch_size=1)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 2)


def exercise_postgres_archive(test, target):
    """Тот же штатный пакет на новой мигрированной PostgreSQL, без внешнего архива."""
    with Session(target) as db:
        admin = User(username="archive_admin", email="archive@example.test", hash_password="fixture",
                     user_data={"role": "admin"})
        db.add(admin)
        db.flush()
        article = Article(title="До обработки", slug="archive-pg", content="<p>Дата 1862 или 1863</p>",
                          author_id=admin.id, status="published")
        source = ResearchSource(title="Источник", source_type="archive", fingerprint="c"*64)
        db.add_all([article, source])
        db.flush()
        entity = HistoricalEntity(kind="person", canonical_name="Иоанн", slug="archive-person",
                                  primary_article_id=article.id)
        db.add(entity)
        db.flush()
        actor_id, article_id = admin.id, article.id
        group, _ = make_conflict(db, actor_id, article_id, entity.id, source.id, "archive", "Дата 1862 или 1863")
        db.commit()
    with patch.object(batch, "SessionFactory", side_effect=lambda: Session(target)):
        test.assertEqual(batch.run(actor_id=actor_id, article_id=article_id, dry_run=True, emit=lambda line: None)[0], 1)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).count(), 0)
        batch.run(actor_id=actor_id, article_id=article_id, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            row = db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.assertion_group_id == group))
            test.assertIsNotNone(row)
            question_id = row.id
            resolve_question(db, actor_id, row.id, expected_version=row.version, action="reject", reason="Проверено")
            db.commit()
        batch.run(actor_id=actor_id, article_id=article_id, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).count(), 1)
            test.assertEqual(db.get(ResearchSuggestion, question_id).status, "rejected")
            test.assertEqual(db.get(Article, article_id).content, "<p>Дата 1862 или 1863</p>")
            test.assertEqual(db.query(ArticleRevision).count(), 0)

        # Два независимых подключения, одинаковый диапазон, старт до получения блокировки.
        ready = Barrier(2, timeout=15)
        original_load = batch._load_batch
        def simultaneous(db, **kwargs):
            ready.wait()
            return original_load(db, **kwargs)
        with patch.object(batch, "_load_batch", side_effect=simultaneous):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(batch.run, actor_id=actor_id, article_id=article_id,
                    dry_run=False, emit=lambda line: None) for _ in range(2)]
                for future in futures:
                    test.assertEqual(future.result(timeout=30)[0], 1)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).count(), 1)
            row = db.get(ResearchSuggestion, question_id)
            test.assertEqual(row.status, "rejected")
            test.assertEqual([entry["action"] for entry in row.decision_history], ["reject"])


        # Решения, принятые в отдельной транзакции непосредственно перед
        # началом блокирующего чтения, не отменяются архивным проходом.
        for decision, expected_status in (("keep_conflict", "accepted"), ("defer", "deferred"), ("reject", "rejected")):
            with Session(target) as db:
                row = db.get(ResearchSuggestion, question_id)
                if row.status != "pending":
                    resolve_question(db, actor_id, question_id, expected_version=row.version,
                        action="reopen", reason="Повторная ручная проверка")
                    db.commit()
            entered, changed = Event(), Event()
            def waiting_decision(db, **kwargs):
                entered.set()
                if not changed.wait(15):
                    raise RuntimeError("Не получено решение редактора")
                return original_load(db, **kwargs)
            with patch.object(batch, "_load_batch", side_effect=waiting_decision):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(batch.run, actor_id=actor_id, article_id=article_id,
                        dry_run=False, emit=lambda line: None)
                    test.assertTrue(entered.wait(15))
                    try:
                        with Session(target) as db:
                            row = db.get(ResearchSuggestion, question_id)
                            resolve_question(db, actor_id, row.id, expected_version=row.version,
                                action=decision, reason="Независимое решение")
                            db.commit()
                    finally:
                        changed.set()
                    test.assertEqual(future.result(timeout=30)[0], 1)
            with Session(target) as db:
                row = db.get(ResearchSuggestion, question_id)
                test.assertEqual(row.status, expected_status)
                test.assertEqual(row.decision_history[-1]["action"], decision)


        # Группа меняется после первоначального плана и до блокировки группы.
        original_group_lock = batch._locked_group
        with Session(target) as db:
            ids = [row.id for row in db.query(HistoricalAssertion).filter_by(group_id=group).order_by(HistoricalAssertion.id)]
            source_id = db.query(ResearchSource).one().id
        for mutation in ("evidence", "relation"):
            entered, changed = Event(), Event()
            def waiting_group(db, actor, group_id):
                entered.set()
                if not changed.wait(15):
                    raise RuntimeError("Не получено изменение исторического материала")
                return original_group_lock(db, actor, group_id)
            with patch.object(batch, "_locked_group", side_effect=waiting_group):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(batch.run, actor_id=actor_id, article_id=article_id,
                        dry_run=False, emit=lambda line: None)
                    test.assertTrue(entered.wait(15))
                    try:
                        with Session(target) as db:
                            if mutation == "evidence":
                                add_evidence(db, actor_id, ids[1], source_id=source_id,
                                    character="refutes", quote="Новое свидетельство")
                            else:
                                link_alternatives(db, actor_id, ids[0], ids[1], "contradiction", note="Уточнена связь")
                            db.commit()
                    finally:
                        changed.set()
                    test.assertEqual(future.result(timeout=30)[0], 1)
            with Session(target) as db:
                row = db.get(ResearchSuggestion, question_id)
                test.assertEqual(row.status, "pending")
                test.assertEqual(row.decision_history[-1]["action"], "new_evidence")
                resolve_question(db, actor_id, row.id, expected_version=row.version,
                    action="reject", reason="Повторно проверен изменившийся материал")
                db.commit()

        # Редактор успевает изменить опубликованный фрагмент до блокировки статьи;
        # пакет обязан перечитать HTML и не переносить прежний контекст.
        entered, changed = Event(), Event()
        def waiting(db, **kwargs):
            entered.set()
            if not changed.wait(15):
                raise RuntimeError("Не получено подтверждение изменения статьи")
            return original_load(db, **kwargs)
        with patch.object(batch, "_load_batch", side_effect=waiting):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(batch.run, actor_id=actor_id, article_id=article_id,
                    dry_run=False, emit=lambda line: None)
                test.assertTrue(entered.wait(15))
                try:
                    with Session(target) as db:
                        db.get(Article, article_id, with_for_update=True).content = "<p>Новый текст</p>"
                        db.commit()
                finally:
                    changed.set()
                test.assertEqual(future.result(timeout=30)[0], 1)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).count(), 1)
            test.assertEqual(db.get(ResearchSuggestion, question_id).status, "rejected")
            test.assertEqual(db.get(Article, article_id).content, "<p>Новый текст</p>")


        # У точной цитаты нового автоматического вопроса изменяется содержание
        # либо цитата удаляется до блокирующего чтения статьи.
        for change in ("edit", "delete"):
            with Session(target) as db:
                article = db.get(Article, article_id)
                article.content = "<p>Новый текст</p>"
                entity_id = db.query(HistoricalEntity).one().id
                new_group, _ = make_conflict(db, actor_id, article_id, entity_id,
                    source_id, f"citation-{change}", "Новый текст")
                citation_id = db.query(ArticleCitation).filter_by(quote="Новый текст").order_by(
                    ArticleCitation.id.desc()).first().id
                db.commit()
            entered, changed = Event(), Event()
            def waiting_citation(db, **kwargs):
                entered.set()
                if not changed.wait(15):
                    raise RuntimeError("Не получено изменение цитаты")
                return original_load(db, **kwargs)
            with patch.object(batch, "_load_batch", side_effect=waiting_citation):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(batch.run, actor_id=actor_id, article_id=article_id,
                        dry_run=False, emit=lambda line: None)
                    test.assertTrue(entered.wait(15))
                    try:
                        with Session(target) as db:
                            db.get(Article, article_id, with_for_update=True)
                            citation = db.get(ArticleCitation, citation_id)
                            if change == "edit":
                                citation.quote = ""
                            else:
                                db.delete(citation)
                            db.commit()
                    finally:
                        changed.set()
                    test.assertEqual(future.result(timeout=30)[0], 1)
            with Session(target) as db:
                test.assertEqual(db.query(ResearchSuggestion).filter_by(assertion_group_id=new_group).count(), 0)


        # Реальный ReviewConflict внутри штатной регистрации (SAVEPOINT):
        # переход к следующему кандидату должен завершиться успешно.
        from services import archive_research_review as archive_service
        with Session(target) as db:
            db.get(Article, article_id).content = "<p>Первая цитата</p><p>Вторая цитата</p>"
            entity_id = db.query(HistoricalEntity).one().id
            group_a, _ = make_conflict(db, actor_id, article_id, entity_id, source_id,
                "registration-first", "Первая цитата")
            group_b, _ = make_conflict(db, actor_id, article_id, entity_id, source_id,
                "registration-second", "Вторая цитата")
            db.commit()
        original_register = archive_service.register_assertion_question
        def conflicting_registration(db, actor, **kwargs):
            if kwargs["group_id"] == group_a:
                kwargs["fragment"] = "Фрагмент отсутствует в статье"
            return original_register(db, actor, **kwargs)
        messages = []
        with patch.object(archive_service, "register_assertion_question", side_effect=conflicting_registration):
            batch.run(actor_id=actor_id, article_id=article_id, dry_run=False, emit=messages.append)
        test.assertEqual(json.loads(messages[-1])["archive_review"]["context_conflict"], 1)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).filter_by(assertion_group_id=group_a).count(), 0)
            test.assertEqual(db.query(ResearchSuggestion).filter_by(assertion_group_id=group_b).count(), 1)
        batch.run(actor_id=actor_id, article_id=article_id, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            test.assertEqual(db.query(ResearchSuggestion).filter_by(assertion_group_id=group_a).count(), 1)
            test.assertEqual(db.query(ResearchSuggestion).filter_by(assertion_group_id=group_b).count(), 1)

        # Предварительный профиль на 100 синтетических статьях в отдельной БД.
        import time
        import tracemalloc
        with Session(target) as db:
            db.add_all([Article(title="Лабораторный текст", slug=f"lab-archive-{i}",
                content="<p>Родился в 1862 году. Ссылка [12]</p>",
                status="published", author_id=actor_id) for i in range(100)])
            db.commit()

        # Предыдущий пакет фиксируется, второй откатывается целиком после
        # обработки двух статей; повтор не создаёт дубликатов.
        with Session(target) as db:
            first, second, third = [row.id for row in db.query(Article).filter(
                Article.slug.like("lab-archive-%")).order_by(Article.id).limit(3)]
        original_refresh = batch.refresh_assertion_questions
        def fail_third(db, article, actor, **kwargs):
            result = original_refresh(db, article, actor, **kwargs)
            if article.id == third:
                raise RuntimeError("Искусственная ошибка в конце второго пакета")
            return result
        with patch.object(batch, "refresh_assertion_questions", side_effect=fail_third):
            with test.assertRaises(RuntimeError):
                batch.run(actor_id=actor_id, batch_size=2, limit=4, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            test.assertGreater(db.query(ResearchSuggestion).filter_by(article_id=first).count(), 0)
            test.assertEqual(db.query(ResearchSuggestion).filter(
                ResearchSuggestion.article_id.in_([second, third])).count(), 0)
        batch.run(actor_id=actor_id, batch_size=2, limit=4, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            counts = {key: db.query(ResearchSuggestion).filter_by(article_id=key).count()
                      for key in (first, second, third)}
            test.assertGreater(min(counts.values()), 0)
        batch.run(actor_id=actor_id, batch_size=2, limit=4, dry_run=False, emit=lambda line: None)
        with Session(target) as db:
            test.assertEqual(counts, {key: db.query(ResearchSuggestion).filter_by(article_id=key).count()
                                    for key in (first, second, third)})
        for size in (10, 50, 100):
            # Каждый размер стартует с одной и той же исходной очередью.
            with Session(target) as db:
                db.query(ResearchSuggestion).filter(ResearchSuggestion.article_id != article_id).delete()
                db.commit()
            forecasts = {}
            for mode in ("dry-run", "apply", "repeat"):
                count = [0]
                opened = {}
                durations = []
                first_lock = {}
                lock_bounds = []
                def query(conn, cursor, statement, params, context, many):
                    count[0] += 1
                    if "FOR UPDATE" in statement.upper():
                        first_lock.setdefault(id(conn), time.perf_counter())
                def begin(conn):
                    opened[id(conn)] = time.perf_counter()
                def end(conn):
                    now = time.perf_counter()
                    start = opened.pop(id(conn), None)
                    if start is not None:
                        durations.append(now - start)
                    start = first_lock.pop(id(conn), None)
                    if start is not None:
                        lock_bounds.append(now - start)
                callbacks = [("before_cursor_execute", query), ("begin", begin), ("commit", end), ("rollback", end)]
                for name, callback in callbacks:
                    event.listen(target, name, callback)
                messages = []
                tracemalloc.start()
                start = time.perf_counter()
                try:
                    processed, _ = batch.run(actor_id=actor_id, batch_size=size,
                        dry_run=mode == "dry-run", emit=messages.append)
                    elapsed = time.perf_counter() - start
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                    for name, callback in callbacks:
                        event.remove(target, name, callback)
                report = json.loads(messages[-1])["outcomes"]
                forecasts[mode] = report
                print("А02.4_PG_BATCH " + json.dumps(dict(
                    mode=mode, batch_size=size, articles=processed, SQL=count[0], seconds=round(elapsed, 3),
                    articles_per_second=round(processed / elapsed, 2), peak_python_bytes=peak,
                    max_transaction_ms=round(max(durations, default=0) * 1000, 2),
                    max_lock_window_upper_ms=round(max(lock_bounds, default=0) * 1000, 2),
                    outcomes=report), ensure_ascii=False))
                test.assertEqual(processed, 101)
            test.assertEqual(forecasts["dry-run"], forecasts["apply"])
            test.assertEqual(sum(v["created"] for v in forecasts["repeat"].values()), 0)

        # Отзыв роли между транзакциями: первая страница уже завершена, вторая запрещена.
        revoked = False
        def revoke(message):
            nonlocal revoked
            if not revoked and message.startswith("Обработано статей:"):
                with Session(target) as db:
                    user = db.get(User, actor_id)
                    user.user_data = {**user.user_data, "role": "editor"}
                    db.commit()
                revoked = True
        try:
            with test.assertRaises(PermissionError):
                batch.run(actor_id=actor_id, batch_size=1, limit=2, dry_run=False, emit=revoke)
            test.assertTrue(revoked)
        finally:
            with Session(target) as db:
                user = db.get(User, actor_id)
                user.user_data = {**user.user_data, "role": "admin"}
                db.commit()
