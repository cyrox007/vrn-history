import unittest

from components.models import HistoricalEntity
from components.models.research import ArticleProfile
from test_public_routes_runtime import PublicRouteRuntimeTests


class HistoricalEntityRouteTests(PublicRouteRuntimeTests):
    def setUp(self):
        super().setUp()
        self.entity = HistoricalEntity(
            kind="person",
            canonical_name=self.article.title,
            slug="ivan-petrov-person",
            primary_article=self.article,
        )
        self.article.profile = ArticleProfile(
            kind="person",
            church_rank="Иерей",
            entity=self.entity,
        )
        self.draft_entity = HistoricalEntity(
            kind="person",
            canonical_name=self.draft.title,
            slug="draft-person",
            primary_article=self.draft,
        )
        self.draft.profile = ArticleProfile(kind="person", entity=self.draft_entity)
        self.db.add_all([self.entity, self.draft_entity])
        self.db.commit()

    def test_person_card_and_article_link_render_end_to_end(self):
        entity_path = self._url("public.person_detail", entity_slug=self.entity.slug)
        card = self._get(entity_path)
        self.assertEqual(card.status_code, 200, card.data[:500])
        body = card.get_data(as_text=True)
        self.assertIn("Иерей Иван Петров", body)
        self.assertIn("Связанные публикации", body)

        article_path = self._url(
            "public.article_detail_with_category",
            category_slug=self.category.slug,
            article_slug=self.article.slug,
        )
        article = self._get(article_path)
        self.assertEqual(article.status_code, 200, article.data[:500])
        self.assertIn(entity_path, article.get_data(as_text=True))

    def test_draft_and_wrong_kind_cards_are_404(self):
        self.assertEqual(
            self._get(self._url("public.person_detail", entity_slug=self.draft_entity.slug)).status_code,
            404,
        )
        self.assertEqual(
            self._get(self._url("public.church_detail", entity_slug=self.entity.slug)).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
