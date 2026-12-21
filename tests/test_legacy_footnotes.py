import json
import unittest
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from components.models import Article, ResearchSuggestion
from components.models.article_revision import ArticleRevision
from database import Base
from scripts.backfill_legacy_footnotes import run
from services.article_footnotes import render_article_footnotes
from services.legacy_footnotes import plan
from services.research_data import sync_article_research
from test_research_sources import payload, source

REF = "(ВорЕВ, 1901. № 17. Ч. офиц. С. 314)"
S = dict(title="Ведомости, 1901", publication="Воронежские епархиальные ведомости",
         publication_year=1901, issue="17. Ч. офиц.", pages="314")


class LegacyFootnotesTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def article(self, body, *sources, status="published"):
        article = Article(title="Опубликованная статья", content=body, status=status,
                          slug="old-url", created_at=datetime(2023, 5, 1))
        self.db.add(article)
        sync_article_research(self.db, article, payload(*({**source(), **row} for row in sources)))
        self.db.commit()
        return article

    def execute(self, **args):
        log = []
        summary = run(self.db, emit=log.append, **args)
        return summary["total"], json.loads(log[0])["run_id"]

    def test_no_source_dry_run_and_repeat_no_duplicate(self):
        article = self.article(f"<p>Запись {REF}</p>")
        self.assertEqual(self.execute()[0],
                         {"articles": 1, "links": 0, "review_cases": 1, "manual_articles": 1})
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        _, run_id = self.execute(apply=True)
        self.execute(apply=True)
        self.assertEqual(self.db.query(ResearchSuggestion).one().evidence_text, REF)
        self.assertNotIn("data-citation-key", article.content)
        self.assertEqual(self.db.query(ArticleRevision).count(), 0)
        self.execute(rollback=UUID(run_id))
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)

    def test_exact_reuse_preservation_repeat_and_rollback(self):
        original = f"<P class='test'><b>Содержание</b>&nbsp;{REF}</P>\n"
        article = self.article(original, S)
        key = article.citations[0].citation_key
        before = (article.slug, article.author_id, article.created_at)
        totals, run_id = self.execute(apply=True)
        self.assertEqual(totals["links"], 1)
        marker = f'<sup data-citation-key="{key}">[]</sup>'
        self.assertEqual(original, article.content.replace(marker, ""))
        self.assertEqual(before, (article.slug, article.author_id, article.created_at))
        body, notes = render_article_footnotes(article)
        self.assertIn('href="#footnote-1"', body)
        self.assertEqual(notes[0]["citation"].citation_key, key)
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)
        self.assertEqual(self.db.query(ArticleRevision).count(), 2)
        self.assertEqual(self.execute(rollback=UUID(run_id))[0]["restored"], 1)
        self.assertEqual(article.content, original)
        self.assertEqual(article.citations[0].citation_key, key)

    def test_mixed_old_manual_and_new_citations(self):
        article = self.article(f"<p>{REF} [7] <a href='#broken'>[2]</a></p>", S)
        native = f'<sup data-citation-key="{article.citations[0].citation_key}">[]</sup>'
        article.content += "<p>Новая сноска" + native + "</p><p>Традиционная <sup>3</sup></p>"
        self.db.commit()
        totals, _ = self.execute(apply=True)
        self.assertEqual(totals["links"], 1)
        self.assertEqual(totals["review_cases"], 3)
        self.assertIn("<a href='#broken'>[2]</a>", article.content)
        self.assertEqual(article.content.count(native), 2)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 3)

    def test_no_guess_for_other_sections_malformed_or_conflicting_sources(self):
        article = self.article(
            f"<p>{REF}</p><p>(ВорЕВ, 1901. № 17. Ч. неофиц. С. 314)</p>"
            "<p>(ВорЕВ, 1901. № 17, неполная запись)</p>"
            "<p><a href='https://example.test/'>не библиографическая ссылка</a></p>",
            S, {**S, "title": "Другая запись тех же метаданных"},
        )
        self.assertEqual(self.execute(apply=True)[0]["review_cases"], 3)
        self.assertEqual(plan(article)[1], 0)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 3)

    def test_secure_against_other_articles_and_subsequent_edits(self):
        article = self.article(f"<p>{REF}</p>", S)
        modified, run_id = self.execute(apply=True)
        self.assertEqual(modified["links"], 1)
        article.content += "<p>Редактор добавил абзац</p>"
        self.db.commit()
        self.assertEqual(self.execute(rollback=UUID(run_id))[0]["conflict"], 1)
        self.assertIn("Редактор добавил", article.content)
        other = Article(title="Другая", slug="other", content=f"<p>{REF}</p>")
        self.db.add(other)
        self.db.commit()
        self.assertEqual(self.execute(article_id=other.id)[0]["links"], 0)

    def test_drafts_do_not_enter_the_batch(self):
        self.article(f"<p>{REF}</p>", S, status="draft")
        self.assertEqual(self.execute(apply=True)[0]["articles"], 0)

    def test_markup_preserved_on_plain_legacy_article(self):
        body = '<p><i>Текст</i><a href="https://example.test/article">ссылка</a></p>'
        article = self.article(body)
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)
        self.assertEqual(article.content, body)
        self.assertEqual(str(render_article_footnotes(article)[0]), body)

    def test_numeric_refs_are_not_source_ordinals_and_archive_is_verbatim(self):
        archive = "(ГАВО. Ф. 1. Оп. 2. Д. 3. Л. 4)"
        raw = f"<p>[1] Запись {archive}; версия источника {REF.replace(' № ', '&nbsp;№&nbsp;')}</p>"
        article = self.article(raw, S, dict(title=archive, archive_code="Ф. 1. Оп. 2. Д. 3. Л. 4"))
        totals, _ = self.execute(apply=True)
        self.assertEqual((totals["links"], totals["review_cases"]), (2, 1))
        self.assertEqual(self.db.query(ResearchSuggestion).one().evidence_text, "[1]")
        self.assertIn(archive, article.content)
        self.assertIn("&nbsp;№&nbsp;", article.content)

    def test_database_migration_constraint_and_protected_downgrade(self):
        import importlib.util
        from pathlib import Path
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(
            "legacy_note_migration",
            Path(__file__).resolve().parents[1] / "alembic/versions/f90c8c0b27a4_legacy_citation_suggestions.py",
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            checks = {row["name"]: row["sqltext"] for row in sa.inspect(conn).get_check_constraints("research_suggestions")}
            self.assertNotIn("'citation'", checks[migration.CHECK])
            migration.upgrade()
        self.article(f"<p>{REF}</p>")
        self.execute(apply=True)
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            with self.assertRaisesRegex(RuntimeError, "Export or roll back"):
                migration.downgrade()
            self.assertEqual(conn.execute(sa.text("SELECT COUNT(*) FROM research_suggestions")).scalar(), 1)

    def test_observed_combined_issue_and_number_before_year(self):
        combined = "(ЦВ, 1910. № 19/20. Ч. офиц. С. 153)"
        reversed_order = "(ВорЕВ № 11, 1905. Ч. офиц. С. 206)"
        missing_part = "(ВорЕВ № 12, 1910. С. 113)"
        original = f"<p>{combined}</p><p>{reversed_order}</p><p>{missing_part}</p>"
        article = self.article(
            original,
            dict(title="Церковные ведомости", publication="Церковные ведомости", publication_year=1910, issue="19/20. Ч. офиц.", pages="153"),
            {**S, "publication_year": 1905, "issue": "11. Ч. офиц.", "pages": "206"},
            {**S, "publication_year": 1910, "issue": "12. Ч. офиц.", "pages": "113"},
            dict(title="Церковные ведомости", publication="Церковные ведомости", publication_year=1910, issue="19-20. Ч. офиц.", pages="153"),
        )
        self.assertEqual(self.execute()[0]["links"], 2)
        self.assertEqual(article.content, original)
        totals, run_id = self.execute(apply=True)
        self.assertEqual((totals["links"], totals["review_cases"]), (2, 1))
        markers = [f'<sup data-citation-key="{row.citation_key}">[]</sup>' for row in article.citations]
        self.assertIn(f"{combined}{markers[0]}", article.content)
        self.assertIn(f"{reversed_order}{markers[1]}", article.content)
        self.assertNotIn(markers[2], article.content)
        self.assertNotIn(markers[3], article.content)
        self.assertEqual(self.db.query(ResearchSuggestion).one().evidence_text, missing_part)
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)
        self.assertEqual(self.execute(rollback=UUID(run_id))[0]["restored"], 1)
        self.assertEqual(article.content, original)

    def test_supplement_never_matches_another_part_of_same_issue(self):
        ref = "(ВорЕВ, 1898. № 21. Приложение. С. 1)"
        supplement = {**S, "publication_year": 1898, "issue": "21. Приложение", "pages": "1"}
        ordinary = {**supplement, "issue": "21. Ч. офиц."}
        article = self.article(f"<p>{ref}</p>", supplement, ordinary)
        expected = article.citations[0].citation_key
        matched, count, pending = plan(article)
        self.assertEqual(count, 1)
        self.assertFalse(pending)
        self.assertIn(f'data-citation-key="{expected}"', matched)
        article.citations.pop(0)
        self.assertEqual(plan(article)[1], 0)
        self.assertEqual(sum(plan(article)[2].values()), 1)
