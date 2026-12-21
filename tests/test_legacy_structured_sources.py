"""Structured legacy evidence through the existing backfill command."""
import json
import os
import unittest
from uuid import UUID, uuid4

from sqlalchemy import create_engine, func, select
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.orm import Session

from components.models import Article, ResearchSuggestion
from components.models.research import ArticleSource
from components.models.source import ArticleCitation, ResearchSource
from database import Base
from setting import config
from scripts.backfill_legacy_footnotes import run
from services.research_sources import get_or_create_source


class StructuredLegacyBackfillTests(unittest.TestCase):
    def setUp(self):
        target = os.environ.get("TEST_REVERSE_INDEX_POSTGRES")
        if target is None and os.environ.get("RUN_SERVICE_INTEGRATION") == "1":
            self.assertEqual(config.DB_NAME, "vrn_history_integration")
            target = config.database_url()
        self.engine = create_engine(target or "sqlite://")
        self.schema = "structured_" + uuid4().hex if target else None
        if self.schema:
            with self.engine.begin() as conn:
                conn.execute(CreateSchema(self.schema))
        self.conn = self.engine.connect()
        if self.schema:
            self.conn.exec_driver_sql(f"SET search_path TO {self.schema}")
        Base.metadata.create_all(self.conn)
        self.conn.commit()
        self.db = Session(self.conn)

    def tearDown(self):
        self.db.close()
        self.conn.close()
        if self.schema:
            with self.engine.begin() as conn:
                conn.execute(DropSchema(self.schema, cascade=True))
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
        self.assertEqual((3, 3, 2, 1, 1), tuple((dry["total"] | dry["structured"])[k] for k in (
            "articles", "structured_sources", "structured_links", "review_cases", "manual_articles",
        )))
        self.assertEqual({"created": 1, "reused": 1}, dry["sources"])
        self.assertEqual(0, self.db.scalar(select(func.count()).select_from(ArticleCitation)))
        lines = []
        apply = run(self.db, apply=True, emit=lines.append)
        run_id = UUID(json.loads(lines[0])["run_id"])
        self.assertEqual(2, apply["structured"]["structured_links"])
        verified = self.db.get(Article, first_id)
        self.assertEqual(original, (verified.content, verified.updated_at, verified.sources[0].id, existing.id))
        link = verified.citations[0]
        self.assertEqual((existing.id, "л. 4 об.", "Подлинник"), (link.source_id, link.pages, link.note))
        self.assertEqual(1, self.db.scalar(select(func.count()).select_from(ResearchSuggestion)))
        self.assertEqual(0, run(self.db, apply=True, emit=silent)["structured"]["structured_links"])
        undo = run(self.db, rollback=run_id, emit=silent)
        self.assertEqual(2, undo["total"]["restored"])
        self.assertEqual(0, self.db.scalar(select(func.count()).select_from(ArticleCitation)))
        verified = self.db.get(Article, first_id)
        self.assertEqual(original, (verified.content, verified.updated_at, verified.sources[0].id, existing.id))
        self.assertEqual(2, self.db.scalar(select(func.count()).select_from(ResearchSource)))

    def test_strict_identity_and_preserved_native_citation(self):
        official = dict(title="Ведомости", publication="Ведомости", publication_year=1901, issue="17. Ч. офиц.")
        first = get_or_create_source(self.db, official | {"url": "https://example.test/Scan"})
        other_url = get_or_create_source(self.db, official | {"url": "https://example.test/scan"})
        different_part = get_or_create_source(self.db, official | {
            "issue": "17. Ч. неофиц.", "url": "https://example.test/Scan",
        })
        key = str(uuid4())
        article = Article(slug="identity", title="Материал", content="<p>Исходный текст</p>", status="published")
        article.sources.extend([
            ArticleSource(position=0, **official),
            ArticleSource(position=1, **official, url=first.url, pages="314"),
            ArticleSource(position=2, **(official | {"issue": "17. Ч. неофиц."}),
                          url=different_part.url, pages="315"),
        ])
        article.citations.append(ArticleCitation(
            citation_key=key, source_id=other_url.id, position=5, pages="9",
        ))
        self.db.add(article)
        self.db.commit()
        logs = []
        result = run(self.db, apply=True, emit=logs.append)
        self.assertEqual(2, result["structured"]["structured_links"])
        self.assertEqual(1, result["review_formats"]["structured-ambiguous"])
        self.assertEqual({first.id, other_url.id, different_part.id}, {row.source_id for row in article.citations})
        run_id = UUID(json.loads(logs[0])["run_id"])
        self.assertEqual(1, run(self.db, rollback=run_id, emit=lambda _: None)["total"]["restored"])
        self.assertEqual([key], [row.citation_key for row in article.citations])
        self.assertEqual(3, len(article.sources))
