import unittest

import test_search_entities as base_search
from components.models.historical_event import HistoricalEvent, HistoricalEventParticipant
from services.public_search import search_public_entities_filtered


class StructuredSearchFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base_search.PublicEntitySearchRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = base_search.PublicEntitySearchRuntimeTests(
            methodName="test_entity_search_is_morphological_and_public_only"
        )
        self.fixture.setUp()

        self.public_event = HistoricalEvent(
            event_type="service",
            title="Служение в Покровском храме",
            date_qualifier="between",
            start_year=1892,
            end_year=1896,
            place_entity=self.fixture.church,
            origin_article=self.fixture.fixture.article,
        )
        self.public_event.participants.append(
            HistoricalEventParticipant(entity=self.fixture.person, role="subject")
        )
        self.draft_event = HistoricalEvent(
            event_type="service",
            title="Черновое служение",
            date_qualifier="exact",
            start_year=1905,
            place_entity=self.fixture.church,
            origin_article=self.fixture.fixture.draft,
        )
        self.draft_event.participants.append(
            HistoricalEventParticipant(entity=self.fixture.person, role="subject")
        )
        self.fixture.fixture.db.add_all([self.public_event, self.draft_event])
        self.fixture.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def test_kind_place_and_period_use_confirmed_event_evidence(self):
        rows = search_public_entities_filtered(
            self.fixture.fixture.db,
            kind="person",
            place_entity_id=self.fixture.church.id,
            year_from=1890,
            year_to=1899,
        )
        self.assertEqual([row.entity.id for row in rows], [self.fixture.person.id])
        self.assertEqual([event.id for event in rows[0].events], [self.public_event.id])

    def test_draft_origin_event_cannot_satisfy_public_filters(self):
        rows = search_public_entities_filtered(
            self.fixture.fixture.db,
            query="Иван",
            kind="person",
            place_entity_id=self.fixture.church.id,
            year_from=1900,
            year_to=1910,
        )
        self.assertEqual(rows, [])

    def test_public_search_page_renders_evidence_and_validates_period(self):
        response = self.fixture.fixture._get(
            self.fixture.fixture._url("public.search")
            + f"?kind=person&place={self.fixture.church.id}&year_from=1890&year_to=1899"
        )
        self.assertEqual(response.status_code, 200, response.data[:500])
        text = response.get_data(as_text=True)
        self.assertIn("Иван Петров", text)
        self.assertIn("Служение в Покровском храме", text)
        self.assertNotIn("Черновое служение", text)
        self.assertIn("noindex,follow", text)

        invalid = self.fixture.fixture._get(
            self.fixture.fixture._url("public.search") + "?year_from=1900&year_to=1890"
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("Начальный год не может быть позже конечного.", invalid.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
