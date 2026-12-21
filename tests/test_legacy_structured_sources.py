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
from services.public_sources import get_public_source, get_public_source_ids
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

    def test_text_and_legacy_rows_share_a_source_and_the_same_locator_once(self):
        title = "Воронежские епархиальные ведомости"
        url = "https://example.test/Scan"
        ref = "(ВорЕВ, 1901. № 17. Ч. офиц. С. 314)"
        text = f'<p><a href="{url}">{ref}</a> {ref} (ВорЕВ, 1901. № 17. Ч. офиц. С. 315).</p>'
        article = Article(slug="same-text-row", title="Материал", content=text, status="published")
        row = ArticleSource(title=title, publication=title, publication_year=1901,
                            issue="17. Ч. офиц.", pages="С. 314", note="Подлинная подпись", url=url, position=0)
        article.sources.append(row)
        self.db.add(article)
        self.db.commit()
        emit = lambda _: None

        dry = run(self.db, emit=emit)
        self.assertEqual({"created": 1, "reused": 0}, dry["sources"])
        self.assertEqual(text, article.content)
        self.assertFalse(article.citations)
        self.assertEqual(0, self.db.scalar(select(func.count()).select_from(ResearchSource)))
        result = run(self.db, apply=True, emit=emit)
        self.assertEqual(dry, result)
        self.assertEqual(2, len(article.citations))
        first, second = sorted(article.citations, key=lambda x: x.position)
        self.assertEqual((row.pages, "Подлинная подпись", url), (first.pages, first.note, first.source.url))
        self.assertEqual(("315", first.source_id), (second.pages, second.source_id))
        self.assertEqual(2, article.content.count(f'data-citation-key="{first.citation_key}"'))
        self.assertIn(f'<a href="{url}">{ref}</a>', article.content)
        self.assertIn("Из исходных ссылок статьи", second.note)
        self.assertEqual(2, len(article.sources))
        snapshot = (article.content, tuple(x.citation_key for x in article.citations))
        self.assertEqual(0, run(self.db, apply=True, emit=emit)["total"]["links"])
        self.assertEqual(snapshot, (article.content, tuple(x.citation_key for x in article.citations)))

    def test_rollback_restores_public_visibility_without_deleting_shared_catalogue(self):
        fields = {"title": "Служебное дело", "archive_code": "ГАВО. Ф. 1. Оп. 2. Д. 7"}
        def create(name):
            item = Article(slug=name, title=name, content="<p>Исходный текст</p>", status="published")
            item.sources.append(ArticleSource(**fields, pages="Л. 24 об.", position=0))
            return item

        article, other = create("legacy-a"), create("legacy-b")
        self.db.add_all([article, other])
        self.db.commit()
        target, second = article.id, other.id
        original = (article.content, article.updated_at, article.sources[0].id)
        emit = lambda _: None
        logs = []
        self.assertEqual({}, get_public_source_ids(self.db, article))
        run(self.db, apply=True, article_id=target, emit=logs.append)
        source_id = article.citations[0].source_id
        self.assertTrue(self.db.get(ResearchSource, source_id).legacy_backfill_only)
        self.assertEqual([target], [x["id"] for x in get_public_source(self.db, source_id)["items"]])
        self.assertEqual({}, get_public_source_ids(self.db, other))
        rollback = run(self.db, rollback=UUID(json.loads(logs[0])["run_id"]), article_id=target, emit=emit)
        self.assertEqual(1, rollback["total"]["restored"])
        self.assertIsNone(get_public_source(self.db, source_id))
        self.assertEqual({}, get_public_source_ids(self.db, article))
        self.assertEqual(original, (article.content, article.updated_at, article.sources[0].id))
        self.assertFalse(article.citations)
        self.assertIsNotNone(self.db.get(ResearchSource, source_id))

        logs = []
        run(self.db, apply=True, article_id=target, emit=logs.append)
        self.assertEqual(source_id, article.citations[0].source_id)
        other.citations.append(ArticleCitation(source_id=source_id, position=0, pages="Л. 24 об."))
        self.db.commit()
        self.assertEqual(2, get_public_source(self.db, source_id)["total"])
        run_id = UUID(json.loads(logs[0])["run_id"])
        self.assertEqual(1, run(self.db, rollback=run_id, article_id=target, emit=emit)["total"]["restored"])
        self.assertEqual([second], [x["id"] for x in get_public_source(self.db, source_id)["items"]])
        self.assertEqual({}, get_public_source_ids(self.db, article))
        self.assertEqual(source_id, other.citations[0].source_id)

    def test_rollback_does_not_remove_later_normalized_editor_changes(self):
        article = Article(slug="later-edit", title="Материал", content="<p>Текст</p>", status="published")
        article.sources.append(ArticleSource(title="Документ", archive_code="ГАВО. Д. 1", position=0))
        self.db.add(article)
        self.db.commit()
        logs = []
        run(self.db, apply=True, article_id=article.id, emit=logs.append)
        article.citations[0].note = "Новая редакторская подпись"
        self.db.commit()
        result = run(self.db, rollback=UUID(json.loads(logs[0])["run_id"]), article_id=article.id, emit=lambda _: None)
        self.assertEqual(1, result["total"]["conflict"])
        self.assertEqual("Новая редакторская подпись", article.citations[0].note)
