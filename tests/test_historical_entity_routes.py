import unittest

import test_public_routes_runtime as public_routes
from components.models import Article, HistoricalEntity, HistoricalEvent, HistoricalEventParticipant
from components.models.research import ArticleProfile


class HistoricalEntityRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_routes.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_routes.PublicRouteRuntimeTests(
            methodName="test_home_category_article_and_alphabetical_pages_render"
        )
        self.fixture.setUp()
        self.entity = HistoricalEntity(
            kind="person",
            canonical_name=self.fixture.article.title,
            slug="ivan-petrov-person",
            primary_article=self.fixture.article,
        )
        self.fixture.article.profile = ArticleProfile(
            kind="person",
            church_rank="Иерей",
            entity=self.entity,
        )
        self.draft_entity = HistoricalEntity(
            kind="person",
            canonical_name=self.fixture.draft.title,
            slug="draft-person",
            primary_article=self.fixture.draft,
        )
        self.fixture.draft.profile = ArticleProfile(
            kind="person",
            entity=self.draft_entity,
        )
        self.fixture.db.add_all([self.entity, self.draft_entity])
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def test_person_card_and_article_link_render_end_to_end(self):
        entity_path = self.fixture._url(
            "public.person_detail", entity_slug=self.entity.slug
        )
        card = self.fixture._get(entity_path)
        self.assertEqual(card.status_code, 200, card.data[:500])
        body = card.get_data(as_text=True)
        self.assertIn("Иерей Иван Петров", body)
        self.assertIn("Связанные публикации", body)

        article_path = self.fixture._url(
            "public.article_detail_with_category",
            category_slug=self.fixture.category.slug,
            article_slug=self.fixture.article.slug,
        )
        article = self.fixture._get(article_path)
        self.assertEqual(article.status_code, 200, article.data[:500])
        self.assertIn(entity_path, article.get_data(as_text=True))

    def test_public_card_shows_confirmed_timeline_but_not_draft_origin_event(self):
        published_event = HistoricalEvent(
            event_type="birth",
            title="Рождение",
            description="Родился в 1871 году.",
            date_qualifier="exact",
            start_year=1871,
            origin_article=self.fixture.article,
        )
        published_event.participants.append(
            HistoricalEventParticipant(entity=self.entity, role="subject")
        )

        hidden_origin = Article(
            title="Черновой материал о персоне",
            content="<p>Не опубликован.</p>",
            slug="person-hidden-event-origin",
            status="draft",
            category=self.fixture.category,
        )
        hidden_origin.profile = ArticleProfile(kind="person", entity=self.entity)
        hidden_event = HistoricalEvent(
            event_type="appointment",
            title="Назначение",
            description="Секрет из черновика 1901 года.",
            date_qualifier="exact",
            start_year=1901,
            origin_article=hidden_origin,
        )
        hidden_event.participants.append(
            HistoricalEventParticipant(entity=self.entity, role="subject")
        )
        self.fixture.db.add_all([published_event, hidden_origin, hidden_event])
        self.fixture.db.commit()

        entity_path = self.fixture._url(
            "public.person_detail", entity_slug=self.entity.slug
        )
        response = self.fixture._get(entity_path)
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)
        self.assertIn("Хронология", body)
        self.assertIn("1871", body)
        self.assertIn("Родился в 1871 году.", body)
        self.assertNotIn("Секрет из черновика", body)
        self.assertNotIn("1901", body)

    def test_draft_and_wrong_kind_cards_are_404(self):
        draft_path = self.fixture._url(
            "public.person_detail", entity_slug=self.draft_entity.slug
        )
        wrong_kind_path = self.fixture._url(
            "public.church_detail", entity_slug=self.entity.slug
        )
        self.assertEqual(self.fixture._get(draft_path).status_code, 404)
        self.assertEqual(self.fixture._get(wrong_kind_path).status_code, 404)

    def test_entity_card_has_meaningful_title_and_schema_org_person(self):
        entity_path = self.fixture._url(
            "public.person_detail", entity_slug=self.entity.slug
        )
        response = self.fixture._get(entity_path)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(
            "<title>Иерей Иван Петров — Персона | Церковная генеалогия</title>",
            body,
        )
        self.assertIn('"@type": "Person"', body)
        self.assertIn(entity_path, body)

    def test_entity_description_uses_same_normalized_plain_text_in_all_metadata(self):
        from bs4 import BeautifulSoup
        import json
        self.entity.canonical_name="Иван   Петров\n<личное имя>"
        self.fixture.db.commit()
        path=self.fixture._url("public.person_detail",entity_slug=self.entity.slug)
        response=self.fixture._get(path)
        self.assertEqual(200,response.status_code)
        doc=BeautifulSoup(response.data,"html.parser")
        expected="Персона: Иван Петров <личное имя>. Историческая карточка и связанные публикации."
        self.assertEqual(expected,doc.select_one('meta[name=description]')["content"])
        self.assertEqual(expected,doc.select_one('meta[property="og:description"]')["content"])
        self.assertEqual(expected,json.loads(doc.select_one('script[type="application/ld+json"]').string)["description"])
        self.assertEqual(404,self.fixture._get(self.fixture._url("public.person_detail",entity_slug=self.draft_entity.slug)).status_code)

    def test_sitemap_includes_published_entity_but_not_draft_entity(self):
        response = self.fixture._get(self.fixture._url("public.sitemap"))
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        public_path = self.fixture._url(
            "public.person_detail", entity_slug=self.entity.slug
        )
        draft_path = self.fixture._url(
            "public.person_detail", entity_slug=self.draft_entity.slug
        )
        self.assertIn(public_path, body)
        self.assertNotIn(draft_path, body)


if __name__ == "__main__":
    unittest.main()
