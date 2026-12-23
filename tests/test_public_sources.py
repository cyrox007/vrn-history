"""Public reverse bibliography invariants and bounded database work."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch

from flask import Flask
from test_content_cache_regressions import MemoryRedis

import sqlalchemy as sa
from sqlalchemy.orm import Session

from components.models import Article, ArticleCitation, ResearchSource
from components.models.cache_version import get_public_cache_version
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EventCitation, HistoricalEvent, HistoricalEventParticipant
from components.models.research import ArticleProfile, ArticleSource
from database import Base
from services.article_footnotes import render_article_footnotes
from services.public_content import get_public_article
from services.public_sources import (get_public_source, get_public_source_ids, get_public_sources,
                                     public_source_sitemap_ids)
from services.research_sources import CANONICAL_SOURCE_FIELDS
from setting import config


class PublicSourcesTests(unittest.TestCase):
    def setUp(self):
        target = os.environ.get("TEST_REVERSE_INDEX_POSTGRES")
        if target is None and os.environ.get("RUN_SERVICE_INTEGRATION") == "1":
            target = config.database_url()
        self.engine = sa.create_engine(target or "sqlite://")
        if target:
            # Run all tests in a disposable schema in the explicitly supplied test database.
            self.schema = "reverse_index_" + uuid4().hex
            with self.engine.begin() as conn:
                conn.execute(sa.schema.CreateSchema(self.schema))
        self.conn = self.engine.connect()
        if target:
            self.conn.exec_driver_sql(f"SET search_path TO {self.schema}")
        Base.metadata.create_all(self.conn)
        self.conn.commit()
        self.db = Session(self.conn)

    def tearDown(self):
        self.db.close()
        self.conn.close()
        if hasattr(self, "schema"):
            with self.engine.begin() as conn:
                conn.execute(sa.schema.DropSchema(self.schema, cascade=True))
        self.engine.dispose()

    def source(self, **overrides):
        fields = dict(title="Ведомости", source_type="publication", publication="ВЕВ",
                      publication_year=1901, issue="17. Ч. офиц.", url="https://example.test/Scan")
        result = ResearchSource(**(fields | overrides), fingerprint=uuid4().hex)
        self.db.add(result)
        return result

    def article(self, status="published"):
        result = Article(title="Публикация", slug=uuid4().hex, status=status, content="")
        self.db.add(result)
        return result

    def cite(self, article, source, pages=None):
        result = ArticleCitation(article=article, source=source, citation_key=str(uuid4()), pages=pages)
        self.db.add(result)
        return result

    def legacy(self, article, source, **overrides):
        values = {key: getattr(source, key) for key in CANONICAL_SOURCE_FIELDS}
        result = ArticleSource(article=article, **(values | overrides))
        self.db.add(result)
        return result

    @staticmethod
    def marker(key):
        return f'<sup data-citation-key="{key}">[]</sup>'

    def test_reverse_counts_group_articles_and_anchors_match_rendered_notes(self):
        source, other = self.source(), self.source(issue="18")
        a, b = self.article(), self.article()
        first = self.cite(a, source, "314")
        second = self.cite(a, source, "315–317")
        unrelated = self.cite(a, other)
        self.cite(b, source, "320")
        self.cite(self.article("draft"), source, "hidden")
        a.content = "".join(map(self.marker, (
            str(uuid4()), unrelated.citation_key, second.citation_key, first.citation_key, second.citation_key,
        )))
        self.db.commit()
        detail = get_public_source(self.db, source.id)
        self.assertEqual(2, detail["total"])
        article = next(item for item in detail["items"] if item["id"] == a.id)
        anchors = {item["pages"]: item["anchor"] for item in article["citations"]}
        self.assertEqual({"С. 314": "footnote-3", "С. 315–317": "footnote-2"}, anchors)
        rendered = render_article_footnotes(get_public_article(self.db, a.slug))[1]
        self.assertEqual(["315–317", "314"], [note["citation"].pages for note in rendered[1:]])

    def test_exact_legacy_pairs_exclude_ambiguous_and_private_records(self):
        source = self.source()
        isolated = self.source(archive_code="ГАВО-93", url="https://example.test/sealed")
        ambiguous, _ = self.source(issue="19"), self.source(issue="19")
        current = self.article()
        old = self.legacy(current, source, pages="л. 4 об.")
        self.legacy(current, source, url="https://example.test/scan", pages="wrong path")
        self.legacy(current, ambiguous, pages="ambiguous")
        draft = self.article("draft")
        self.cite(draft, isolated, "internal")
        self.legacy(draft, source, pages="internal legacy")
        self.db.commit()
        self.assertEqual({old.id: source.id}, get_public_source_ids(self.db, current))
        self.assertEqual([source.id], [item["id"] for item in get_public_sources(self.db)["items"]])
        self.assertIsNone(get_public_source(self.db, isolated.id))
        self.assertEqual([source.id], public_source_sitemap_ids(self.db))
        self.assertEqual([{"pages": "л. 4 об.", "anchor": "sources-heading"}],
                         get_public_source(self.db, source.id)["items"][0]["citations"])
        current.status = "draft"
        self.db.commit()
        self.assertIsNone(get_public_source(self.db, source.id))
        self.assertEqual([], public_source_sitemap_ids(self.db))

    def test_digital_search_and_distinct_source_identity(self):
        sources = [
            self.source(archive_code="ГАВО. Ф. 1. Д. 12", source_type="archive"),
            self.source(archive_code="ГАВО. Ф. 1. Д. 13", source_type="archive", url="https://[bad"),
            self.source(issue="17. Ч. неофиц.", url="https://example.test/scan"),
            self.source(issue="17. Приложение", url="javascript:alert(1)"),
            self.source(issue="17. Ч. офиц.", url="https://account@example.test/scan"),
        ]
        for source in sources:
            self.cite(self.article(), source)
        self.db.commit()
        results = get_public_sources(self.db, q="ГАВО", source_type="archive", year=1901, digital=True)
        self.assertEqual([sources[0].id], [item["id"] for item in results["items"]])
        self.assertEqual({sources[1].id, sources[3].id, sources[4].id},
                         {item["id"] for item in get_public_sources(self.db, digital=False)["items"]})
        self.assertEqual(5, get_public_sources(self.db, q="1901", per_page=2)["total"])
        self.assertEqual(3, get_public_sources(self.db, q="1901", per_page=2, page=3)["page"])
        self.assertEqual(0, get_public_sources(self.db, q="%")["total"])

    def test_events_require_public_origin_and_a_public_entity_page(self):
        public_origin, private_origin = self.article(), self.article("draft")
        published_entity = HistoricalEntity(kind="person", canonical_name="Персона", slug="public-person")
        private_entity = HistoricalEntity(kind="person", canonical_name="Черновик", slug="private-person")
        self.db.add_all([
            ArticleProfile(article=public_origin, entity=published_entity, kind="person"),
            ArticleProfile(article=private_origin, entity=private_entity, kind="person"),
        ])
        sources = [self.source(issue=str(i)) for i in range(3)]
        for source, origin, entity in zip(sources,
                                          (public_origin, private_origin, public_origin),
                                          (published_entity, published_entity, private_entity)):
            event = HistoricalEvent(event_type="service", title="Отметка редактора", origin_article=origin, start_year=1901)
            event.participants.append(HistoricalEventParticipant(entity=entity))
            event.citations.append(EventCitation(source=source, pages="314", note="Внутренняя запись"))
            self.db.add(event)
        self.db.commit()
        self.assertEqual([sources[0].id], [item["id"] for item in get_public_sources(self.db)["items"]])
        self.assertEqual([sources[0].id], public_source_sitemap_ids(self.db))
        detail = get_public_source(self.db, sources[0].id)
        self.assertEqual(0, detail["total"])
        self.assertEqual("public-person", detail["events"][0]["entity_slug"])
        self.assertEqual("С. 314", detail["events"][0]["pages"])
        self.assertNotIn("Внутренняя", str(detail))
        self.assertIsNone(get_public_source(self.db, sources[1].id))
        self.assertIsNone(get_public_source(self.db, sources[2].id))
        public_origin.status = "draft"
        self.db.commit()
        self.assertIsNone(get_public_source(self.db, sources[0].id))

    def test_cached_catalogue_and_detail_invalidate_across_citation_updates(self):
        app = Flask(__name__)
        app.config["CONTENT_CACHE_ENABLED"] = True
        source, article = self.source(), self.article()
        citation = self.cite(article, source)
        self.db.commit()
        source_id = source.id
        cache = MemoryRedis()
        with app.app_context(), patch("utils.content_cache.redis_client", cache):
            self.assertEqual(1, get_public_sources(self.db)["total"])
            self.assertIsNotNone(get_public_source(self.db, source_id))
            self.assertEqual(2, len(cache.data))
            self.db.delete(citation)
            self.db.commit()
            self.assertEqual(0, get_public_sources(self.db)["total"])
            self.assertIsNone(get_public_source(self.db, source_id))
            # The old stored snapshots are never reused in the new generation.
            self.assertEqual(3, len(cache.data))

    def test_many_articles_use_bounded_queries_and_source_updates_change_generation(self):
        source = self.source()
        for _ in range(104):
            self.cite(self.article(), source)
        self.db.commit()
        source_id = source.id
        statements = []

        def capture(conn, cursor, statement, params, context, executemany):
            statements.append((statement, params))

        sa.event.listen(self.engine, "before_cursor_execute", capture)
        try:
            result = get_public_source(self.db, source_id, page=5, per_page=20)
        finally:
            sa.event.remove(self.engine, "before_cursor_execute", capture)
        self.assertEqual((104, 6, 20), (result["total"], result["pages"], len(result["items"])))
        self.assertLessEqual(len(statements), 6, statements)
        if self.engine.dialect.name == "postgresql":
            # Inspect the real ORM statements with the real bindings on >100 uses.
            def describe(statement, params):
                raw = self.conn.exec_driver_sql("EXPLAIN (FORMAT JSON) " + statement, params).scalar_one()
                return raw[0]["Plan"]
            def nodes(plan):
                return [plan["Node Type"], *(node for child in plan.get("Plans", []) for node in nodes(child))]
            detail_plans = [nodes(describe(statement, params)) for statement, params in statements]
            statements.clear()
            sa.event.listen(self.engine, "before_cursor_execute", capture)
            try:
                self.assertEqual(1, get_public_sources(self.db, q="Ведомости")["total"])
            finally:
                sa.event.remove(self.engine, "before_cursor_execute", capture)
            catalogue_plans = [nodes(describe(statement, params)) for statement, params in statements]
            self.assertEqual(2, len(catalogue_plans))
            print("PostgreSQL EXPLAIN (100+ uses):", {"detail": detail_plans, "catalogue": catalogue_plans})
        version = get_public_cache_version(self.db)
        source.title = "Изменённое название"
        self.db.commit()
        self.assertNotEqual(version, get_public_cache_version(self.db))
        self.assertEqual("Изменённое название", get_public_source(self.db, source_id)["source"]["title"])
