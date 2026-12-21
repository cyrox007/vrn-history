"""Review regressions for shared publication and digital-copy policies."""
import unittest

import test_public_sources as source_tests
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EventCitation, HistoricalEvent, HistoricalEventParticipant
from components.models.historical_geography import HistoricalEntityGeography
from components.models.research import ArticleProfile
from services.bibliographic_formatter import safe_reference_url
from services.historical_entities import get_public_entity
from services.historical_map import get_public_map_points
from services.historical_relations import add_relation_evidence, public_entity_relations
from services.public_sources import get_public_source, get_public_sources
from services.structured_search import structured_search_public_entities


class PublicSourceSafetyReviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = source_tests.PublicSourcesTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db = self.fixture.db

    def test_digital_filter_and_display_share_one_paged_contract(self):
        cases = (
            ("http://example.test/a", True), (" HTTPS://Example.test:8443/a?scan=1#лист ", True),
            ("https://127.0.0.1:8080", True), ("http://[2001:db8::1]:443/a", True),
            ("https://[::ffff:192.0.2.1]/", True), ("https://пример.рф/a", True),
            ("https://example.test:65535/#f", True), ("https://example.test:65536/", False),
            ("https://[2001:db8::zz]/", False), ("https://256.1.1.1/", False),
            ("https://example.test/a b", False), ("https://example.test/a\tb", False),
            ("https://example.test/a\u00a0b", False), ("https://example.test/a\u0002b", False),
            ("https://user:password@example.test/", False), ("https://[bad", False),
            ("https://:443/a", False), ("https:///a", False), ("https://example.test\\a", False),
            ("https://example.test/a\n", False), ("javascript:alert(1)", False),
            ("file:///tmp/scan", False), ("", False), (None, False),
        )
        sources = []
        for i, (url, safe) in enumerate(cases):
            source = self.fixture.source(title=f"Документ {i:02}", url=url)
            self.fixture.cite(self.fixture.article(), source)
            sources.append((source, safe))
            self.assertEqual(safe, bool(safe_reference_url(url)), url)
        self.db.commit()
        for safe in (True, False):
            expected = {source.id for source, valid in sources if valid == safe}
            first = get_public_sources(self.db, digital=safe, per_page=3)
            actual = set()
            for page in range(1, first["pages"] + 1):
                result = get_public_sources(self.db, digital=safe, page=page, per_page=3)
                for item in result["items"]:
                    self.assertEqual(safe, bool(item["url"]))
                    actual.add(item["id"])
            self.assertEqual(expected, actual)
            self.assertEqual(len(expected), first["total"])

    def _entity(self, article, kind, slug):
        entity = HistoricalEntity(kind=kind, canonical_name=slug, slug=slug)
        self.db.add(ArticleProfile(article=article, entity=entity, kind="person" if kind == "person" else "temple"))
        return entity

    def test_events_require_published_origin_and_every_entity_public_across_projections(self):
        origin, draft, location_article = self.fixture.article(), self.fixture.article("draft"), self.fixture.article()
        public = self._entity(origin, "person", "public-person")
        hidden = self._entity(draft, "person", "private-person")
        place = self._entity(location_article, "church", "public-place")
        self.db.add(HistoricalEntityGeography(entity=place, latitude=51.6, longitude=39.2))
        sources = []
        specs = ((origin, (public,)), (None, (public,)), (draft, (public,)), (origin, (public, hidden)))
        for i, (article, participants) in enumerate(specs):
            source = self.fixture.source(issue=str(i))
            event = HistoricalEvent(
                event_type="service", title=f"Событие {i}", origin_article=article,
                start_year=1901 + i, place_entity=place,
            )
            event.participants = [HistoricalEventParticipant(entity=p) for p in participants]
            event.citations.append(EventCitation(source=source, pages="314"))
            self.db.add(event)
            sources.append(source)
        self.db.commit()
        entity = get_public_entity(self.db, "person", public.slug)
        self.assertEqual([1901], [event.start_year for event in entity.events])
        self.assertEqual([1901], list(get_public_map_points(self.db)[0].years))
        search = structured_search_public_entities(self.db, kind="person", event_type="service")
        self.assertEqual([1901], [event.start_year for event in search[0].events])
        self.assertEqual([sources[0].id], [item["id"] for item in get_public_sources(self.db)["items"]])
        self.assertTrue(get_public_source(self.db, sources[0].id)["events"])
        for source in sources[1:]:
            self.assertIsNone(get_public_source(self.db, source.id))

    def test_relation_graph_requires_both_public_endpoints_and_does_not_infer_specific_source(self):
        article, other, draft = self.fixture.article(), self.fixture.article(), self.fixture.article("draft")
        a = self._entity(article, "person", "person-a")
        b = self._entity(other, "person", "person-b")
        c = self._entity(draft, "person", "person-c")
        source = self.fixture.source()
        self.fixture.cite(article, source)
        self.db.flush()
        for endpoint in (b, c):
            add_relation_evidence(
                self.db, source_entity_id=a.id, target_entity_id=endpoint.id,
                relation_type="associated_with", origin_article_id=article.id,
            )
        self.db.commit()
        self.assertEqual([b.id], [edge.other_entity.id for edge in public_entity_relations(self.db, a.id)])
        self.assertEqual((), public_entity_relations(self.db, c.id))
        self.assertEqual([], get_public_source(self.db, source.id)["relations"])
