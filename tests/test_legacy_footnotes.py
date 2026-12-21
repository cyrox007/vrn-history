import json
import unittest
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from components.models import Article, ResearchSuggestion
from components.models.article_revision import ArticleRevision
from components.models.source import ResearchSource
from database import Base
from scripts.backfill_legacy_footnotes import run
from services.article_footnotes import render_article_footnotes
from services.legacy_footnotes import plan, refresh_article_citation_suggestions
from services.research_data import sync_article_research
from services.research_extraction import content_hash, reject_suggestion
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

    def test_new_source_dry_run_repeat_and_rollback(self):
        article = self.article(f"<p>Запись {REF}</p>")
        original = article.content
        planned = run(self.db, emit=lambda _: None)
        self.assertEqual(planned["total"],
                         {"articles": 1, "links": 1, "review_cases": 0, "manual_articles": 0})
        self.assertEqual(planned["sources"], {"created": 1, "reused": 0})
        self.assertEqual(self.db.query(ResearchSource).count(), 0)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)
        _, run_id = self.execute(apply=True)
        citation = article.citations[0]
        self.assertEqual(citation.source.publication, S["publication"])
        self.assertEqual(citation.source.publication_year, 1901)
        self.assertEqual(citation.source.issue, "17. Ч. офиц.")
        self.assertEqual(citation.pages, "314")
        self.assertIn(REF, citation.note)
        self.assertEqual(article.sources[0].note, citation.note)
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)
        self.assertEqual(self.db.query(ResearchSource).count(), 1)
        self.assertEqual(len(article.citations), 1)
        self.assertEqual(self.db.query(ArticleRevision).count(), 2)
        self.execute(rollback=UUID(run_id))
        self.assertEqual(article.content, original)
        self.assertEqual(article.citations, [])
        self.assertEqual(article.sources, [])

    def test_explicit_hyperlink_retains_raw_markup_and_records_origin(self):
        href = "https://archive.example.test/issue-17"
        raw = f"<p><a href='{href}'><b>{REF}</b></a>; <a href='/x'>обычная ссылка</a></p>"
        article = self.article(raw)
        result = run(self.db, apply=True, emit=lambda _: None)
        self.assertEqual(result["total"]["links"], 1)
        citation = article.citations[0]
        self.assertEqual(citation.source.url, href)
        self.assertIn(href, citation.note)
        self.assertIn(raw.split(";")[0] + f'<sup data-citation-key="{citation.citation_key}">[]</sup>',
                      article.content)

    def test_merge_plain_and_anchor_keeps_url_and_both_labels_in_either_order(self):
        for order, year in enumerate((1903, 1904)):
            with self.subTest(order=order):
                plain = REF.replace("1901", str(year))
                label = plain.replace("ВорЕВ", S["publication"])
                href = f"https://archive.example.test/issue-{year}"
                linked = f'<a href="{href}">{label}</a>'
                entries = [plain, linked] if order == 0 else [linked, plain]
                original = "<p>" + "; ".join(entries) + "</p>"
                article = Article(title="Одинаковые ссылки", slug=f"shared-reference-{year}",
                                  content=original, status="published")
                self.db.add(article)
                self.db.commit()
                dry = run(self.db, article_id=article.id, emit=lambda _: None)
                journal = []
                applied = run(self.db, article_id=article.id, emit=journal.append, apply=True)
                self.assertEqual(dry, applied)
                self.assertEqual(applied["sources"], {"created": 1, "reused": 0})
                self.assertEqual(applied["total"]["links"], 2)
                citation = article.citations[0]
                self.assertEqual(len(article.citations), 1)
                self.assertEqual(citation.source.url, href)
                self.assertIn(f"{label} — {href}", citation.note)
                self.assertIn(plain, citation.note)
                marker = f'<sup data-citation-key="{citation.citation_key}">[]</sup>'
                self.assertEqual(article.content.count(marker), 2)
                self.assertEqual(article.content.replace(marker, ""), original)
                self.assertEqual(self.execute(article_id=article.id, apply=True)[0]["links"], 0)
                self.execute(rollback=UUID(json.loads(journal[0])["run_id"]), article_id=article.id)
                self.assertEqual(article.content, original)
                self.assertEqual(article.citations, [])

    def test_conflicting_urls_remain_review_with_origin_urls_and_no_choice(self):
        first, second = "https://archive.example.test/copy-a", "https://digital.example.test/copy-b"
        original = f"<p>{REF}; <a href='{first}'>{REF}</a>; <a href='{second}'>{REF}</a></p>"
        article = self.article(original)
        dry = run(self.db, emit=lambda _: None)
        applied = run(self.db, apply=True, emit=lambda _: None)
        self.assertEqual(dry, applied)
        self.assertEqual(dry["review_formats"], {"conflict": 3})
        self.assertEqual(dry["sources"], {"created": 0, "reused": 0})
        self.assertEqual(article.content, original)
        self.assertEqual(article.citations, [])
        row = self.db.query(ResearchSuggestion).one()
        self.assertEqual(json.loads(row.payload_json)["origin_urls"], [first, second])
        refresh_article_citation_suggestions(self.db, article)
        self.assertEqual(json.loads(row.payload_json)["origin_urls"], [first, second])

    def test_conflicting_url_against_catalogue_in_another_batch_is_not_overwritten(self):
        original = f"<p><a href='https://archive.example.test/original'>{REF}</a></p>"
        first = self.article(original)
        other = Article(title="Второй цифровой экземпляр", slug="conflicting-href", status="published",
                        content=f"<p><a href='https://archive.example.test/other'>{REF}</a></p>")
        self.db.add(other)
        self.db.commit()
        dry = run(self.db, batch_size=1, emit=lambda _: None)
        applied = run(self.db, batch_size=1, apply=True, emit=lambda _: None)
        self.assertEqual(dry, applied)
        self.assertEqual(applied["sources"], {"created": 1, "reused": 0})
        self.assertEqual(applied["review_formats"], {"conflict": 1})
        self.assertEqual(first.citations[0].source.url, "https://archive.example.test/original")
        self.assertEqual(other.citations, [])
        self.assertIn("https://archive.example.test/other",
                      json.loads(self.db.query(ResearchSuggestion).one().payload_json)["origin_urls"])

    def test_inline_split_reference_retains_exact_html_and_does_not_cross_a_block(self):
        url = "https://archives.example.test/17"
        original = ("<P class='mixed'>(<strong>ВорЕВ</strong>, <em>1901</em>.&nbsp;"
                    f"<a href='{url}'><span>№ 17</span></a>. <b>Ч. офиц.</b> С. <i>314</i>)</P>"
                    "<p>(ВорЕВ, 1901.</p><p>№ 18. Ч. офиц. С. 315)</p>")
        article = self.article(original)
        dry = run(self.db, emit=lambda _: None)
        applied = run(self.db, apply=True, emit=lambda _: None)
        self.assertEqual(dry, applied)
        self.assertEqual(applied["total"]["links"], 1)
        citation = article.citations[0]
        self.assertEqual(citation.source.url, url)
        self.assertEqual(citation.pages, "314")
        marker = f'<sup data-citation-key="{citation.citation_key}">[]</sup>'
        self.assertEqual(article.content.replace(marker, ""), original)
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)

    def test_refuses_unsafe_or_unresolved_hyperlink(self):
        article = self.article(f"<p><a href='javascript:alert(1)'>{REF}</a></p>")
        before = article.content
        result = run(self.db, apply=True, emit=lambda _: None)
        self.assertEqual(result["total"]["links"], 0)
        self.assertEqual(result["total"]["review_cases"], 1)
        self.assertEqual(article.content, before)
        self.assertEqual(article.citations, [])

    def test_reuses_catalog_source_across_articles_and_different_page_locators(self):
        text = f"<p>{REF} {REF.replace('314', '315')}</p>"
        first = self.article(text)
        second = Article(title="Соседняя статья", content=text, slug="neighbor", status="published")
        self.db.add(second)
        self.db.commit()
        dry = run(self.db, batch_size=1, emit=lambda _: None)
        applied = run(self.db, batch_size=1, emit=lambda _: None, apply=True)
        self.assertEqual(dry, applied)
        self.assertEqual(applied["sources"], {"created": 1, "reused": 0})
        self.assertEqual(applied["total"]["links"], 4)
        self.assertEqual({row.source_id for row in first.citations}, {row.source_id for row in second.citations})
        self.assertEqual([row.pages for row in second.citations], ["314", "315"])

    def test_reuses_existing_catalog_item_and_does_not_guess_ambiguous_issue(self):
        other = self.article("<p>Отдельная библиография.</p>", S, status="draft")
        original_id = other.citations[0].id
        full_name = REF.replace("ВорЕВ", S["publication"])
        current = Article(title="Другая", slug="cross-reuse", status="published", content=f"<p>{full_name}</p>")
        self.db.add(current)
        self.db.commit()
        result = run(self.db, apply=True, emit=lambda _: None)
        self.assertEqual(result["sources"], {"created": 0, "reused": 1})
        self.assertEqual(current.citations[0].source_id, other.citations[0].source_id)
        self.assertNotEqual(current.citations[0].id, original_id)
        self.assertIn(full_name, current.citations[0].note)

    def test_after_quill_class_order_and_inline_formatting_do_not_duplicate(self):
        article = self.article("<p>Черновик</p>", S)
        key = article.citations[0].citation_key
        article.content = (f'<p><strong>{REF}</strong> <sup class="ql-article-footnote" '
                           f'data-citation-key="{key}">[]</sup></p>')
        before = article.content
        self.db.commit()
        self.assertEqual(self.execute(apply=True)[0]["links"], 0)
        self.assertEqual(article.content, before)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 0)

    def test_review_refresh_updates_stales_revives_and_keeps_rejection(self):
        article = self.article("<p>Старая ссылка [7].</p>")
        self.execute(apply=True)
        row = self.db.query(ResearchSuggestion).one()
        original_run = json.loads(row.payload_json)["run"]
        article.content = "<p>[7] и [7]</p>"
        refresh_article_citation_suggestions(self.db, article)
        self.assertEqual(json.loads(row.payload_json), {"run": original_run, "occurrences": 2})
        self.assertEqual(row.content_hash, content_hash(article.content))
        article.content = "<p>Ссылка удалена.</p>"
        refresh_article_citation_suggestions(self.db, article)
        self.assertEqual(row.status, "stale")
        article.content = "<p>Ссылка вернулась [7].</p>"
        refresh_article_citation_suggestions(self.db, article)
        self.assertEqual(row.status, "pending")
        reject_suggestion(self.db, row, None)
        refresh_article_citation_suggestions(self.db, article)
        self.assertEqual(row.status, "rejected")
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 1)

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
        totals, _ = self.execute(apply=True)
        self.assertEqual((totals["links"], totals["review_cases"]), (1, 2))
        self.assertEqual(plan(article)[1], 0)
        self.assertEqual(self.db.query(ResearchSuggestion).count(), 2)
        self.assertEqual(article.citations[-1].source.issue, "17. Ч. неофиц.")
        self.assertNotIn(article.citations[-1].source_id, {item.source_id for item in article.citations[:-1]})

    def test_secure_against_other_articles_and_subsequent_edits(self):
        article = self.article(f"<p>{REF}</p>", S)
        modified, run_id = self.execute(apply=True)
        self.assertEqual(modified["links"], 1)
        article.content += "<p>Редактор добавил абзац</p>"
        self.db.commit()
        self.assertEqual(self.execute(rollback=UUID(run_id))[0]["conflict"], 1)
        self.assertIn("Редактор добавил", article.content)
        other = Article(title="Другая", slug="other", content=f"<p>{REF}</p>", status="draft")
        self.db.add(other)
        self.db.commit()
        self.assertEqual(self.execute(article_id=other.id)[0]["links"], 0)
        self.assertEqual(other.citations, [])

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
        self.article("<p>[12]</p>")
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
