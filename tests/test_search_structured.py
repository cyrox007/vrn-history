import unittest

import test_public_routes_runtime as public_routes
from components.models import Article, HistoricalEntity, HistoricalEvent, HistoricalEventParticipant
from components.models.research import ArticleProfile
from services.structured_search import list_public_search_places, structured_search_public_entities


class StructuredSearchRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_routes.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_routes.PublicRouteRuntimeTests(
            methodName="test_home_category_article_and_alphabetical_pages_render"
        )
        self.fixture.setUp()

        self.person = HistoricalEntity(
            kind="person",
            canonical_name="Иван Петров",
            slug="ivan-petrov-structured",
            primary_article=self.fixture.article,
        )
        self.fixture.article.profile = ArticleProfile(kind="person", entity=self.person)

        self.draft_person = HistoricalEntity(
            kind="person",
            canonical_name="Иван Петров Черновой",
            slug="ivan-petrov-draft-structured",
            primary_article=self.fixture.draft,
        )
        self.fixture.draft.profile = ArticleProfile(kind="person", entity=self.draft_person)

        church_article = Article(
            title="Покровский храм",
            content="<p>История храма</p>",
            slug="pokrov-structured",
            status="published",
            author=self.fixture.author,
            category=self.fixture.category,
        )
        self.church = HistoricalEntity(
            kind="church",
            canonical_name="Покровский храм",
            slug="pokrov-church-structured",
            primary_article=church_article,
        )
        church_article.profile = ArticleProfile(kind="temple", entity=self.church)

        self.public_event = HistoricalEvent(
            event_type="service",
            title="Служение в Покровском храме",
            date_qualifier="between",
            start_year=1893,
            end_year=1897,
            place_entity=self.church,
            origin_article=self.fixture.article,
        )
        self.public_event.participants.append(
            HistoricalEventParticipant(entity=self.person, role="subject")
        )
        self.appointment_event = HistoricalEvent(
            event_type="appointment",
            title="Назначение в Покровский храм",
            date_qualifier="exact",
            start_year=1888,
            place_entity=self.church,
            origin_article=self.fixture.article,
        )
        self.appointment_event.participants.append(
            HistoricalEventParticipant(entity=self.person, role="subject")
        )
        draft_event = HistoricalEvent(
            event_type="service",
            title="Черновое служение",
            date_qualifier="exact",
            start_year=1895,
            place_entity=self.church,
            origin_article=self.fixture.draft,
        )
        draft_event.participants.append(
            HistoricalEventParticipant(entity=self.draft_person, role="subject")
        )

        self.fixture.db.add_all([
            self.person,
            self.draft_person,
            church_article,
            self.church,
            self.public_event,
            self.appointment_event,
            draft_event,
        ])
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def test_kind_period_place_and_event_type_find_exact_fact(self):
        rows = structured_search_public_entities(
            self.fixture.db,
            kind="person",
            event_type="service",
            year_from=1890,
            year_to=1899,
            place_entity_id=self.church.id,
        )
        self.assertEqual([row.entity.id for row in rows], [self.person.id])
        self.assertEqual([event.id for event in rows[0].events], [self.public_event.id])

        self.assertEqual(
            structured_search_public_entities(
                self.fixture.db,
                kind="person",
                event_type="appointment",
                year_from=1890,
                year_to=1899,
                place_entity_id=self.church.id,
            ),
            [],
        )

    def test_event_type_alone_requires_matching_confirmed_event(self):
        rows = structured_search_public_entities(
            self.fixture.db,
            kind="person",
            event_type="appointment",
        )
        self.assertEqual([row.entity.id for row in rows], [self.person.id])
        self.assertEqual([event.id for event in rows[0].events], [self.appointment_event.id])
        self.assertEqual(
            structured_search_public_entities(self.fixture.db, kind="person", event_type="ordination"),
            [],
        )

    def test_place_choices_are_public_churches_and_places(self):
        self.assertIn(
            self.church.id,
            [entity.id for entity in list_public_search_places(self.fixture.db)],
        )

    def test_search_page_renders_event_context_and_hides_draft(self):
        response = self.fixture._get(
            self.fixture._url("public.search")
            + f"?kind=person&event_type=service&year_from=1890&year_to=1899&place={self.church.id}"
        )
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)
        self.assertIn("Иван Петров", body)
        self.assertIn("Служение в Покровском храме", body)
        self.assertIn("Служение", body)
        self.assertNotIn("Назначение в Покровский храм", body)
        self.assertNotIn("Иван Петров Черновой", body)
        self.assertNotIn("Черновое служение", body)
        self.assertRegex(body, r'name="robots" content="noindex,\s*follow"')

    def test_search_page_validates_reversed_period_and_event_type(self):
        response = self.fixture._get(
            self.fixture._url("public.search") + "?year_from=1900&year_to=1890&event_type=unknown"
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Начальный год не может быть больше конечного.", body)
        self.assertIn("Неизвестный тип исторического факта.", body)


if __name__ == "__main__":
    unittest.main()
