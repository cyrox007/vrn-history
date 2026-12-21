import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from components.models import Article, ArticleCitation, ResearchSource
from database import Base
from services.research_data import sync_article_research
from services.research_sources import (
    _fingerprint, canonical_source_data, get_or_create_source, source_fingerprint,
)


ROOT = Path(__file__).resolve().parents[1]


def payload(*sources):
    return {
        "profile": {
            "kind": "article",
            "alternate_names": None,
            "birth_date": None,
            "death_date": None,
            "church_rank": None,
            "secular_name": None,
            "location": None,
            "founded_year": None,
            "closed_year": None,
            "current_state": None,
        },
        "sources": list(sources),
        "relations": [],
    }


def source(*, pages="10-12", note="Подтверждает факт", issue="13"):
    return {
        "title": "Воронежские епархиальные ведомости",
        "publication": "ВЕВ",
        "publication_year": 1909,
        "issue": issue,
        "pages": pages,
        "archive_code": None,
        "url": "https://example.test/vev-1909-13",
        "note": note,
    }


class ResearchSourceRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _article(self, title, slug):
        article = Article(
            title=title,
            content="<p>Текст</p>",
            slug=slug,
            status="published",
        )
        self.db.add(article)
        self.db.flush()
        return article

    def test_two_articles_reuse_source_but_keep_local_pages_and_notes(self):
        first = self._article("Первый материал", "source-first")
        second = self._article("Второй материал", "source-second")

        sync_article_research(
            self.db, first, payload(source(pages="10-12", note="Первое место"))
        )
        sync_article_research(
            self.db, second, payload(source(pages="40", note="Второе место"))
        )
        self.db.commit()

        self.assertEqual(self.db.query(ResearchSource).count(), 1)
        self.assertEqual(self.db.query(ArticleCitation).count(), 2)
        self.assertEqual(first.citations[0].source_id, second.citations[0].source_id)
        self.assertEqual(first.citations[0].pages, "10-12")
        self.assertEqual(second.citations[0].pages, "40")
        self.assertEqual(first.citations[0].note, "Первое место")
        self.assertEqual(second.citations[0].note, "Второе место")
        # Existing templates still read the compatibility projection.
        self.assertEqual(first.sources[0].pages, "10-12")
        self.assertEqual(second.sources[0].pages, "40")

    def test_resave_replaces_citation_without_duplicating_canonical_source(self):
        article = self._article("Материал", "source-resave")
        sync_article_research(self.db, article, payload(source(pages="1")))
        self.db.commit()
        source_id = article.citations[0].source_id

        sync_article_research(
            self.db, article, payload(source(pages="99", note="Уточнено"))
        )
        self.db.commit()

        self.assertEqual(self.db.query(ResearchSource).count(), 1)
        self.assertEqual(self.db.query(ArticleCitation).count(), 1)
        self.assertEqual(article.citations[0].source_id, source_id)
        self.assertEqual(article.citations[0].pages, "99")
        self.assertEqual(article.citations[0].note, "Уточнено")

    def test_different_issue_creates_distinct_source(self):
        first = self._article("Первый", "different-source-first")
        second = self._article("Второй", "different-source-second")
        sync_article_research(self.db, first, payload(source(issue="13")))
        sync_article_research(self.db, second, payload(source(issue="14")))
        self.db.commit()

        self.assertEqual(self.db.query(ResearchSource).count(), 2)
        self.assertNotEqual(first.citations[0].source_id, second.citations[0].source_id)

    def test_fingerprint_ignores_citation_local_fields_and_normalizes_text(self):
        left = source(pages="1", note="A")
        right = source(pages="999", note="B")
        right["title"] = "  ВОРОНЕЖСКИЕ   ЕПАРХИАЛЬНЫЕ ВЕДОМОСТИ "
        right["publication"] = "вев"

        self.assertEqual(source_fingerprint(left), source_fingerprint(right))

    def test_distinct_case_sensitive_urls_do_not_merge_after_editor_save(self):
        older_data = {**source(), "url": "https://archive.example.test/Scan?folio=A"}
        updated_data = {**older_data, "url": "https://archive.example.test/scan?folio=a"}
        legacy = canonical_source_data(older_data)
        self.assertEqual(_fingerprint(legacy, legacy_url=True),
                         _fingerprint(canonical_source_data(updated_data), legacy_url=True))
        old = ResearchSource(**legacy, fingerprint=_fingerprint(legacy, legacy_url=True))
        self.db.add(old)
        self.db.flush()
        self.assertEqual(get_or_create_source(self.db, older_data).id, old.id)
        self.assertNotEqual(source_fingerprint(older_data), source_fingerprint(updated_data))

        article = self._article("Две ссылки", "case-sensitive-source")
        sync_article_research(self.db, article, payload(older_data, updated_data))
        self.db.commit()
        self.assertEqual([row.source.url for row in article.citations], [older_data["url"], updated_data["url"]])
        self.assertEqual(article.citations[0].source_id, old.id)
        self.assertNotEqual(article.citations[1].source_id, old.id)
        new_source_id = article.citations[1].source_id
        sync_article_research(self.db, article, payload(older_data, updated_data))
        self.db.commit()
        self.assertEqual([row.source_id for row in article.citations], [old.id, new_source_id])
        self.assertEqual(self.db.query(ResearchSource).count(), 2)

    def test_concurrent_fingerprint_collision_reuses_winning_source(self):
        class Nested:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

        session = MagicMock()
        session.begin_nested.return_value = Nested()
        session.flush.side_effect = IntegrityError(
            "INSERT research_sources", {}, Exception("duplicate fingerprint")
        )
        winner = SimpleNamespace(id=41, fingerprint=source_fingerprint(source()))

        with patch(
            "services.research_sources._find_source",
            side_effect=[None, None, winner],
        ) as lookup:
            result = get_or_create_source(session, source())

        self.assertIs(result, winner)
        self.assertEqual(lookup.call_count, 3)
        session.begin_nested.assert_called_once_with()
        session.add.assert_called_once()


class ResearchSourceStaticTests(unittest.TestCase):
    def test_migration_extends_entity_head_and_backfills_legacy_sources(self):
        migration = (
            ROOT / "alembic/versions/d9e4b7c2a510_add_research_sources_and_citations.py"
        ).read_text(encoding="utf-8")
        self.assertIn('down_revision = "c8d3f2a1b640"', migration)
        self.assertIn('"research_sources"', migration)
        self.assertIn('"article_citations"', migration)
        self.assertIn("FROM article_sources", migration)
        self.assertIn("fingerprint", migration)
        self.assertIn("Pages and notes remain citation-local", migration)


if __name__ == "__main__":
    unittest.main()
