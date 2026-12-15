import unittest
from unittest.mock import patch

import test_public_routes_runtime as public_routes
from components.models import Article, HistoricalEntity
from components.models.research import ArticleProfile
from services.public_search import search_public_entities


class PublicEntitySearchRuntimeTests(unittest.TestCase):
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
            slug="ivan-petrov-person",
            primary_article=self.fixture.article,
        )
        self.fixture.article.profile = ArticleProfile(
            kind="person",
            secular_name="Иван Петров",
            entity=self.person,
        )

        self.draft_person = HistoricalEntity(
            kind="person",
            canonical_name="Иван Петров Черновой",
            slug="ivan-petrov-draft",
            primary_article=self.fixture.draft,
        )
        self.fixture.draft.profile = ArticleProfile(
            kind="person",
            secular_name="Иван Петров Черновой",
            entity=self.draft_person,
        )

        self.church_article = Article(
            title="Покровский храм",
            content="<p>История храма</p>",
            slug="pokrov-search",
            status="published",
            author=self.fixture.author,
            category=self.fixture.category,
        )
        self.church = HistoricalEntity(
            kind="church",
            canonical_name="Покровский храм",
            slug="pokrovskiy-hram-search",
            primary_article=self.church_article,
        )
        self.church_article.profile = ArticleProfile(kind="temple", entity=self.church)

        self.fixture.db.add_all([self.person, self.draft_person, self.church_article, self.church])
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def test_entity_search_is_morphological_and_public_only(self):
        people = search_public_entities(self.fixture.db, "Ивана Петрова", limit=5)
        self.assertEqual([entity.id for entity in people], [self.person.id])

        churches = search_public_entities(self.fixture.db, "храмами", limit=5)
        self.assertEqual([entity.id for entity in churches], [self.church.id])

    def test_entity_lookup_hydrates_only_ranked_matches(self):
        from sqlalchemy import event
        from sqlalchemy.orm import Session

        for number in range(100):
            article = Article(title=f"Публикация {number}", content="<p>Текст</p>",
                              slug=f"unrelated-{number}", status="published")
            article.profile = ArticleProfile(kind="person", entity=HistoricalEntity(
                kind="person", canonical_name=f"Александр {number}", slug=f"unrelated-entity-{number}"))
            self.fixture.db.add(article)
        self.fixture.db.commit()
        with Session(self.fixture.engine) as fresh:
            loaded = []
            def count_load(entity, context):
                loaded.append(entity.id)
            event.listen(HistoricalEntity, "load", count_load)
            try:
                result = search_public_entities(fresh, "Ивана Петрова", limit=3)
            finally:
                event.remove(HistoricalEntity, "load", count_load)
            self.assertEqual(len(result), 1)
            self.assertEqual(len(loaded), 1)

    def test_search_suggestions_prioritize_entity_and_keep_article_results(self):
        article_rows = [{
            "title": "Статья об Иване Петрове",
            "slug": "ivan-petrov",
            "category_slug": "clergy",
            "category": "Духовенство",
            "author": "Петров Иван",
        }]
        with patch("views.public.search.views.search_articles", return_value=article_rows) as article_search:
            response = self.fixture._get(
                self.fixture._url("public.search_suggest") + "?q=Ивана%20Петрова"
            )

        self.assertEqual(response.status_code, 200, response.data[:500])
        payload = response.get_json()
        self.assertEqual(payload[0]["result_type"], "entity")
        self.assertEqual(payload[0]["type_label"], "Персона")
        self.assertEqual(payload[0]["title"], "Иван Петров")
        self.assertTrue(payload[0]["url"].endswith("/people/ivan-petrov-person"))
        self.assertEqual(payload[1]["result_type"], "article")
        self.assertEqual(payload[1]["type_label"], "Статья")
        self.assertTrue(payload[1]["url"].endswith("/clergy/ivan-petrov"))
        article_search.assert_called_once()
        self.assertEqual(article_search.call_args.kwargs["limit"], 4)

    def test_search_ui_distinguishes_structured_entities(self):
        root = public_routes.__file__
        self.assertTrue(root)
        from pathlib import Path
        project_root = Path(root).resolve().parents[1]
        template = (project_root / "templates/public/^macros/search/index.html").read_text(encoding="utf-8")
        css = (project_root / "templates/public/^macros/search/style.css").read_text(encoding="utf-8")

        self.assertIn("item.result_type === 'entity'", template)
        self.assertIn("search-suggestion-type", template)
        self.assertIn(".search-suggestion--entity", css)


if __name__ == "__main__":
    unittest.main()

