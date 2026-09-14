import unittest

import test_public_routes_runtime as public_routes
from components.models import HistoricalEntity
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

    def test_draft_and_wrong_kind_cards_are_404(self):
        draft_path = self.fixture._url(
            "public.person_detail", entity_slug=self.draft_entity.slug
        )
        wrong_kind_path = self.fixture._url(
            "public.church_detail", entity_slug=self.entity.slug
        )
        self.assertEqual(self.fixture._get(draft_path).status_code, 404)
        self.assertEqual(self.fixture._get(wrong_kind_path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
