"""Structured legacy evidence through the existing backfill command."""
import json
import unittest
from uuid import UUID

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from components.models import Article, ResearchSuggestion
from components.models.research import ArticleSource
from components.models.source import ArticleCitation, ResearchSource
from database import Base
from scripts.backfill_legacy_footnotes import run
from services.research_sources import get_or_create_source


class StructuredLegacyBackfillTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_existing_cli_is_read_only_idempotent_and_reversible(self):
        title = "Рапорт"
        first = Article(slug="raport-one", title=title, content="<p>Исходный <em>текст</em></p>", status="published")
        second = Article(slug="raport-two", title=title, content="<p>Другая статья</p>", status="published")
        third = Article(slug="raport-three", title=title, content="<p>Без сноски</p>", status="published")
        old = ArticleSource(title=title, archive_code="ГАВО Ф. 1. Оп. 2. Д. 3", pages="л. 4 об.", note="Подлинник", position=0)
        first.sources.append(old)
        second.sources.append(ArticleSource(title="Другой шифр", archive_code="ГАВО Ф. 1. Оп. 2. Д. 4", position=0))
        third.sources.append(ArticleSource(title="Недостаточные сведения", position=0))
        existing = get_or_create_source(self.db, {"title": title, "archive_code": old.archive_code})
        self.db.add_all([first, second, third])
        self.db.commit()
        original = (first.content, first.updated_at, old.id, existing.id)
        first_id = first.id
        silent = lambda _: None
        dry = run(self.db, emit=silent)
        self.assertEqual((3, 3, 2, 1, 1), tuple(dry["total"][k] for k in (
            "articles", "structured_sources", "structured_links", "review_cases", "manual_articles",
        )))
        self.assertEqual({"created": 1, "reused": 1}, dry["sources"])
        self.assertEqual(0, self.db.scalar(select(func.count()).select_from(ArticleCitation)))
        lines = []
        apply = run(self.db, apply=True, emit=lines.append)
        run_id = UUID(json.loads(lines[0])["run_id"])
        self.assertEqual(2, apply["total"]["structured_links"])
        verified = self.db.get(Article, first_id)
        self.assertEqual(original, (verified.content, verified.updated_at, verified.sources[0].id, existing.id))
        link = verified.citations[0]
        self.assertEqual((existing.id, "л. 4 об.", "Подлинник"), (link.source_id, link.pages, link.note))
        self.assertEqual(1, self.db.scalar(select(func.count()).select_from(ResearchSuggestion)))
        self.assertEqual(0, run(self.db, apply=True, emit=silent)["total"]["structured_links"])
        undo = run(self.db, rollback=run_id, emit=silent)
        self.assertEqual(2, undo["total"]["restored"])
        self.assertEqual(0, self.db.scalar(select(func.count()).select_from(ArticleCitation)))
        verified = self.db.get(Article, first_id)
        self.assertEqual(original, (verified.content, verified.updated_at, verified.sources[0].id, existing.id))
        self.assertEqual(2, self.db.scalar(select(func.count()).select_from(ResearchSource)))
