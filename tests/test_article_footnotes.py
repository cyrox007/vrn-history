import unittest
from uuid import uuid4

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from bs4 import BeautifulSoup
from sqlalchemy.orm import Session

from components.models import Article
from database import Base
from services.article_footnotes import render_article_footnotes
from services.bibliographic_formatter import article_bibliography
from services.article_revisions import restore_snapshot, snapshot_article
from services.public_content import get_public_article
from services.research_data import sync_article_research
from test_research_sources import payload, source
from utils.html_sanitizer import sanitize_rich_html


def citation(**attrs):
    return {**source(), "citation_key": str(uuid4()), **attrs}


def marker(row):
    return f'<sup data-citation-key="{row["citation_key"]}">[]</sup>'


class FootnoteTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def save(self, *rows, content=None, slug="test-article", status="published"):
        article = self.db.scalar(sa.select(Article).where(Article.slug == slug))
        if not article:
            article = Article(title="Текст", slug=slug, status=status, content="")
            self.db.add(article)
        article.content = sanitize_rich_html(content if content is not None else
                                           "<p>" + "".join(map(marker, rows)) + "</p>")
        sync_article_research(self.db, article, payload(*rows))
        self.db.commit()
        return article

    def render(self, slug="test-article"):
        return render_article_footnotes(get_public_article(self.db, slug))

    def test_plain_article(self):
        self.save(content="<p>Старый текст x<sup>2</sup></p>")
        body, notes = self.render()
        self.assertIn("x<sup>2</sup>", body)
        self.assertEqual([], notes)

    def test_numbering_reuse_and_backlinks(self):
        first, second, third = citation(pages="12"), citation(pages="18"), citation(pages="7")
        article = self.save(first, second, third, content=marker(third)+marker(first)+marker(second)+marker(first))
        body, notes = self.render()
        soup = BeautifulSoup(body, "html.parser")
        self.assertEqual(["[1]", "[2]", "[3]", "[2]"], [a.get_text() for a in soup.select("sup > a")])
        self.assertEqual(["footnote-ref-2-1", "footnote-ref-2-2"], notes[1]["refs"])
        self.assertEqual([7, 12, 18], [int(n["citation"].pages) for n in notes])
        self.assertEqual(1, len({c.source_id for c in article.citations}))

        self.save(first, second, third, content=marker(third)+marker(second)+marker(third))
        body, notes = self.render()
        self.assertEqual(["[1]", "[2]", "[1]"], [
            a.get_text() for a in BeautifulSoup(body, "html.parser").select("sup > a")
        ])

    def test_edit_reorder_repeat_and_restore_keep_keys(self):
        a, b = citation(pages="1"), citation(pages="2")
        article = self.save(a, b)
        initial = snapshot_article(article)
        old_ids = {row.citation_key: row.id for row in article.citations}
        self.save(b, {**a, "pages": "20"}, content=marker(a)+marker(b))
        self.assertEqual(old_ids, {row.citation_key: row.id for row in article.citations})
        self.assertEqual("20", self.render()[1][0]["citation"].pages)
        self.save(b)
        restore_snapshot(self.db, article, initial)
        self.db.commit()
        self.assertEqual([a["citation_key"], b["citation_key"]],
                         [row.citation_key for row in article.citations])
        self.assertEqual("1", self.render()[1][0]["citation"].pages)
        self.assertEqual(initial, snapshot_article(article))

    def test_old_snapshot_without_keys_restores(self):
        a = citation()
        article = self.save(a)
        before = snapshot_article(article)
        before["core"]["content"] = "<p>Старый текст</p>"
        before["sources"][0].pop("citation_key")
        before["sources"][0].pop("quote")
        restore_snapshot(self.db, article, before)
        self.db.commit()
        self.assertTrue(article.citations[0].citation_key)
        self.assertEqual([], self.render()[1])

    def test_unavailable_citation_cannot_be_resolved_or_removed(self):
        a = citation(title="Только в черновике")
        self.save(a, slug="hidden-source", status="draft")
        self.assertIsNone(get_public_article(self.db, "hidden-source"))
        b = citation()
        article = self.save(b)
        with self.assertRaisesRegex(ValueError, "отсутствующий источник"):
            self.save(content=marker(a))
        self.db.rollback()
        with self.assertRaisesRegex(ValueError, "отсутствующий источник"):
            sync_article_research(self.db, article, payload())
        self.db.rollback()
        self.assertEqual(b["citation_key"], article.citations[0].citation_key)
        article.content = marker(a)  # Legacy/corrupt state cannot expose another article.
        body, notes = self.render()
        self.assertEqual([], notes)
        self.assertNotIn("Только в черновике", body)

    def test_data_attributes_are_scoped_and_note_is_plain_text(self):
        a = citation(note="<b>Текст примечания</b>", url="file:///not-public")
        key = a["citation_key"]
        self.save(a, content=marker(a)+f'<span data-citation-key="{key}" data-other="1">Обычный текст</span>')
        body, notes = self.render()
        self.assertIn("&lt;b&gt;Текст примечания&lt;/b&gt;", body)
        self.assertNotIn("file:", body)
        self.assertNotIn("data-other", body)
        self.assertNotIn("data-citation-key", body)
        self.assertEqual("<b>Текст примечания</b>", notes[0]["citation"].note)

    def test_one_hundred_distinct_markers_do_not_increase_query_count(self):
        self.save(citation(), slug="single")
        self.save(*(citation(pages=str(i), issue=str(i)) for i in range(1, 101)), slug="hundred")
        counts = []
        for slug in ("single", "hundred"):
            statements = []
            def listener(_conn, _cursor, statement, *_):
                statements.append(statement)
            sa.event.listen(self.engine, "before_cursor_execute", listener)
            try:
                with Session(self.engine) as session:
                    article = get_public_article(session, slug)
                    body, notes = render_article_footnotes(article)
                    bibliography = article_bibliography(article.sources, article.citations)
                    self.assertEqual(len(bibliography), len(notes))
            finally:
                sa.event.remove(self.engine, "before_cursor_execute", listener)
            counts.append(len(statements))
        self.assertEqual(counts[0], counts[1])
        self.assertEqual(100, len(notes))
        self.assertIn("[100]", body)

    def test_migration_backfill_and_rollback_preserve_records(self):
        # The repository's versions directory is not a Python package.
        from importlib.util import module_from_spec, spec_from_file_location
        from pathlib import Path
        spec = spec_from_file_location("citation_migration", Path(__file__).parents[1] /
                                       "alembic/versions/f89b4c1832ae_article_citation_keys.py")
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE article_citations"))
            conn.execute(sa.text("CREATE TABLE article_citations "
                                 "(id INTEGER PRIMARY KEY, article_id INTEGER NOT NULL, pages VARCHAR(80))"))
            conn.execute(sa.text("INSERT INTO article_citations VALUES (1, 3, '10'), (2, 3, '20')"))
            operations = Operations(MigrationContext.configure(conn))
            with Operations.context(operations.get_context()):
                module.upgrade()
                rows = conn.execute(sa.text("SELECT id, pages, citation_key FROM article_citations ORDER BY id")).all()
                self.assertEqual(2, len({row.citation_key for row in rows}))
                self.assertTrue(all(len(row.citation_key) == 36 for row in rows))
                module.downgrade()
            self.assertEqual([(1, "10"), (2, "20")],
                             conn.execute(sa.text("SELECT id, pages FROM article_citations ORDER BY id")).all())
            self.assertNotIn("citation_key", [col["name"] for col in sa.inspect(conn).get_columns("article_citations")])
