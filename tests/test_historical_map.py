import unittest
from pathlib import Path

from werkzeug.datastructures import MultiDict

import test_admin_runtime_routes as admin_routes
import test_public_routes_runtime as public_routes
from components.models import (
    Article,
    HistoricalEntity,
    HistoricalEntityGeography,
    HistoricalEvent,
)
from components.models.research import ArticleProfile
from services.historical_map import (
    get_public_map_points,
    parse_geography_form,
    save_entity_geography,
)


ROOT = Path(__file__).resolve().parents[1]


class HistoricalMapValidationTests(unittest.TestCase):
    def test_coordinate_validation_accepts_comma_and_rejects_partial_or_out_of_range(self):
        payload = parse_geography_form(MultiDict({
            "latitude": "51,6608",
            "longitude": "39.2003",
            "label": "Воронеж",
            "precision": "exact",
        }))
        self.assertAlmostEqual(payload["latitude"], 51.6608)
        self.assertAlmostEqual(payload["longitude"], 39.2003)
        self.assertEqual(payload["label"], "Воронеж")

        with self.assertRaisesRegex(ValueError, "вместе"):
            parse_geography_form(MultiDict({"latitude": "51.6"}))
        with self.assertRaisesRegex(ValueError, "-90"):
            parse_geography_form(MultiDict({"latitude": "91", "longitude": "39"}))
        with self.assertRaisesRegex(ValueError, "точность"):
            parse_geography_form(MultiDict({
                "latitude": "51", "longitude": "39", "precision": "street",
            }))


class HistoricalMapRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_routes.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_routes.PublicRouteRuntimeTests(
            methodName="test_home_category_article_and_alphabetical_pages_render"
        )
        self.fixture.setUp()

        self.church = HistoricalEntity(
            kind="church",
            canonical_name="Казанский храм",
            slug="kazanskiy-hram-church",
            primary_article=self.fixture.article,
        )
        self.fixture.article.profile = ArticleProfile(
            kind="temple",
            location="Воронеж",
            founded_year=1900,
            entity=self.church,
        )
        self.church.geography = HistoricalEntityGeography(
            latitude=51.6608,
            longitude=39.2003,
            label="Воронеж",
            precision="exact",
        )

        self.draft_place = HistoricalEntity(
            kind="place",
            canonical_name="Скрытое место",
            slug="hidden-place",
            primary_article=self.fixture.draft,
        )
        self.fixture.draft.profile = ArticleProfile(
            kind="article",
            entity=self.draft_place,
        )
        self.draft_place.geography = HistoricalEntityGeography(
            latitude=50.0,
            longitude=40.0,
            label="Не публиковать",
            precision="approximate",
        )
        self.fixture.db.add_all([self.church, self.draft_place])
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def test_save_and_delete_geography_on_canonical_entity(self):
        payload = parse_geography_form(MultiDict({
            "latitude": "51.7",
            "longitude": "39.3",
            "label": "Новая подпись",
            "precision": "approximate",
        }))
        geography = save_entity_geography(self.fixture.db, self.church.id, payload)
        self.assertAlmostEqual(geography.latitude, 51.7)
        self.assertEqual(geography.label, "Новая подпись")

        cleared = save_entity_geography(
            self.fixture.db,
            self.church.id,
            parse_geography_form(MultiDict()),
        )
        self.assertIsNone(cleared)
        self.assertIsNone(self.church.geography)

    def test_public_projection_excludes_draft_entity_and_draft_origin_event(self):
        visible_event = HistoricalEvent(
            event_type="consecrated",
            title="Освящение",
            date_qualifier="exact",
            start_year=1901,
            place_entity=self.church,
            origin_article=self.fixture.article,
        )
        hidden_origin = Article(
            title="Черновик о событии",
            content="<p>draft</p>",
            slug="hidden-map-event",
            status="draft",
            category=self.fixture.category,
        )
        hidden_event = HistoricalEvent(
            event_type="closed",
            title="Секретное закрытие",
            date_qualifier="exact",
            start_year=1937,
            place_entity=self.church,
            origin_article=hidden_origin,
        )
        self.fixture.db.add_all([visible_event, hidden_origin, hidden_event])
        self.fixture.db.commit()

        points = get_public_map_points(self.fixture.db)
        self.assertEqual([point.entity.id for point in points], [self.church.id])
        self.assertEqual(points[0].event_count, 1)
        self.assertEqual(points[0].years, (1900, 1901))

    def test_public_map_route_renders_only_published_geocoded_entities(self):
        response = self.fixture._get(self.fixture._url("public.historical_map"))
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)
        self.assertIn("Историческая карта", body)
        self.assertIn("Казанский храм", body)
        self.assertIn("historical-map-data", body)
        self.assertIn('id="historical-map-fallback"', body)
        self.assertNotIn("Скрытое место", body)
        self.assertNotIn("Не публиковать", body)


class HistoricalMapAdminRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_routes.AdminRuntimeRouteTests.setUpClass()

    def setUp(self):
        self.fixture = admin_routes.AdminRuntimeRouteTests(
            methodName="test_dashboard_and_major_admin_lists_render_with_sqlite_data"
        )
        self.fixture.setUp()
        self.church = HistoricalEntity(
            kind="church",
            canonical_name="Покровский храм",
            slug="pokrovskiy-hram-church",
            primary_article=self.fixture.article,
        )
        self.fixture.article.profile = ArticleProfile(
            kind="temple",
            location="Воронеж",
            entity=self.church,
        )
        self.fixture.db.add(self.church)
        self.fixture.db.commit()
        self.church_id = self.church.id
        self.url = self.fixture._url("admin.historical_map")

    def tearDown(self):
        self.fixture.tearDown()

    def test_admin_route_saves_validates_and_deletes_geography(self):
        response = self.fixture.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.data[:500])
        self.assertIn("Покровский храм".encode(), response.data)

        response = self.fixture.client.post(
            self.url,
            data={
                "entity_id": str(self.church_id),
                "latitude": "51,6608",
                "longitude": "39.2003",
                "label": "Воронеж",
                "precision": "exact",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200, response.data[:500])
        self.assertIn("Координаты исторической сущности сохранены".encode(), response.data)
        church = self.fixture._fresh(HistoricalEntity, self.church_id)
        self.assertAlmostEqual(church.geography.latitude, 51.6608)
        self.assertEqual(church.geography.precision, "exact")

        response = self.fixture.client.post(
            self.url,
            data={
                "entity_id": str(self.church_id),
                "latitude": "91",
                "longitude": "39",
                "label": "Ошибка",
                "precision": "exact",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("значение должно быть от -90 до 90".encode(), response.data)
        church = self.fixture._fresh(HistoricalEntity, self.church_id)
        self.assertAlmostEqual(church.geography.latitude, 51.6608)
        self.assertEqual(church.geography.label, "Воронеж")

        response = self.fixture.client.post(
            self.url,
            data={
                "entity_id": str(self.church_id),
                "latitude": "",
                "longitude": "",
                "label": "",
                "precision": "approximate",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Точка удалена с исторической карты".encode(), response.data)
        self.assertIsNone(self.fixture._fresh(HistoricalEntity, self.church_id).geography)

    def test_editor_cannot_manage_historical_map(self):
        self.fixture._login_as(self.fixture.editor_id)
        response = self.fixture.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(self.fixture._url("admin.dashboard")))


class HistoricalMapFallbackTests(unittest.TestCase):
    def test_leaflet_failure_keeps_readable_object_list(self):
        template = (ROOT / "templates/public/map/index.html").read_text(encoding="utf-8")
        script = (ROOT / "static/js/historical-map.js").read_text(encoding="utf-8")

        self.assertIn('id="historical-map-fallback"', template)
        self.assertIn("Список остаётся доступен", template)
        self.assertIn("typeof window.L === 'undefined'", script)
        self.assertIn("Интерактивная карта временно недоступна", script)
        self.assertNotIn("fallback.hidden = true", script)
        self.assertIn("Keep the text list visible", script)


if __name__ == "__main__":
    unittest.main()
