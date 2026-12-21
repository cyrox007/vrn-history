import unittest

from bs4 import BeautifulSoup
from sqlalchemy import select

from components.models import ArticleCitation
from services.research_data import sync_article_research
import test_public_routes_runtime as public_tests
from test_article_footnotes import citation, marker
from test_research_sources import payload


class SourceRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_tests.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_tests.PublicRouteRuntimeTests()
        self.fixture.setUp()

    def tearDown(self):
        self.fixture.tearDown()

    def soup(self, path):
        response = self.fixture._get(path)
        self.assertEqual(response.status_code, 200, response.data[:500])
        return BeautifulSoup(response.get_data(as_text=True), "html.parser")

    def test_public_catalog_article_to_source_and_back(self):
        fixture = self.fixture
        first = citation(pages="314", archive_code="ГАВО Ф. 1")
        second = citation(pages="318", archive_code="ГАВО Ф. 1")
        fixture.article.content = "<p>" + marker(first) + marker(second) + "</p>"
        sync_article_research(fixture.db, fixture.article, payload(first, second))
        fixture.db.commit()
        article_id = fixture.article.id
        source_id = fixture.db.scalar(select(ArticleCitation.source_id).where(
            ArticleCitation.article_id == article_id))
        article_path = fixture._url("public.article_detail_with_category",
                                    category_slug=fixture.category.slug, article_slug=fixture.article.slug)
        source_path = fixture._url("public.source_detail", source_id=source_id)
        article = self.soup(article_path)
        self.assertTrue(article.select_one(".article-footnote-preview a[href='%s']" % source_path))
        self.assertTrue(article.select_one("#footnote-1 a[href='%s']" % source_path))
        self.assertTrue(article.select_one("section[aria-labelledby=sources-heading] a[href='%s']" % source_path))
        catalog = self.soup("/sources/?q=ГАВО&year=1909")
        self.assertEqual(catalog.select_one("meta[name=robots]")["content"], "noindex, follow")
        self.assertTrue(catalog.select_one("a[href='%s']" % source_path))
        detail = self.soup(source_path)
        self.assertEqual(len(detail.select("section[aria-labelledby=publications-heading] > ul > li")), 1)
        for anchor in ("footnote-1", "footnote-2"):
            self.assertTrue(detail.select_one("a[href='%s#%s']" % (article_path, anchor)))
        self.assertTrue(detail.select_one("link[rel=canonical]")["href"].endswith(source_path))

    def test_draft_only_card_and_out_of_range_are_not_public(self):
        fixture = self.fixture
        only = citation(issue="99")
        sync_article_research(fixture.db, fixture.draft, payload(only))
        fixture.db.commit()
        source_id = fixture.db.scalar(select(ArticleCitation.source_id).where(
            ArticleCitation.article_id == fixture.draft.id))
        self.assertEqual(fixture._get(f"/sources/{source_id}/").status_code, 404)
        self.assertEqual(fixture._get("/sources/?page=99").status_code, 404)
        self.assertIn("Источники не найдены", self.soup("/sources/").get_text())
