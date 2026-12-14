import unittest
from contextlib import ExitStack
from datetime import date, datetime
from unittest.mock import patch

from flask import url_for
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, Category, User
from components.models.user import default_user_data
from database import Base
from setting import config


class PublicRouteRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.base_url = cls.app.config["PUBLIC_BASE_URL"]

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()

        self.root = Category(name="Церковная история", slug="history", description="<p>История</p>")
        self.category = Category(name="Духовенство", slug="clergy", parent=self.root)
        self.empty_leaf = Category(name="Пустая", slug="empty-leaf")
        self.author = User(
            username="publicauthor",
            email="author@example.test",
            hash_password="unused",
            user_data={**default_user_data(), "firstname": "Иван", "surname": "Петров"},
        )
        self.article = Article(
            title="Иерей Иван Петров",
            content="<p>Подробная биография священнослужителя.</p>",
            slug="ivan-petrov",
            status="published",
            author=self.author,
            category=self.category,
            commemoration_date=date.today().replace(year=1900),
            commemoration_type="clergy_death",
            created_at=datetime(2026, 1, 1),
            updated_at=datetime(2026, 2, 1),
        )
        self.orphan = Article(
            title="Материал без раздела",
            content="<p>Текст</p>",
            slug="orphan-public",
            status="published",
            author=self.author,
            category=None,
            created_at=datetime(2026, 1, 2),
        )
        self.draft = Article(
            title="Черновик",
            content="<p>Не публиковать</p>",
            slug="draft-public",
            status="draft",
            author=self.author,
            category=self.category,
            created_at=datetime(2026, 1, 3),
        )
        self.db.add_all(
            [self.root, self.category, self.empty_leaf, self.author, self.article, self.orphan, self.draft]
        )
        self.db.commit()

        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(
            patch("views.public.article.views.get_article_recommendations", return_value=[])
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/", base_url=self.base_url):
            return url_for(endpoint, **values)

    def _get(self, path, **kwargs):
        return self.client.get(path, base_url=self.base_url, **kwargs)

    def test_home_category_article_and_alphabetical_pages_render(self):
        cases = (
            (self._url("public.home"), b""),
            (self._url("public.articles_by_category", category_slug=self.category.slug), "Духовенство".encode()),
            (
                self._url(
                    "public.article_detail_with_category",
                    category_slug=self.category.slug,
                    article_slug=self.article.slug,
                ),
                "Иерей Иван Петров".encode(),
            ),
            (self._url("public.article_detail", article_slug=self.orphan.slug), "Материал без раздела".encode()),
            (self._url("public.alphabetical"), b""),
        )
        for path, marker in cases:
            with self.subTest(path=path):
                response = self._get(path)
                self.assertEqual(response.status_code, 200, response.data[:500])
                if marker:
                    self.assertIn(marker, response.data)

    def test_legacy_and_wrong_category_article_urls_redirect_to_canonical(self):
        legacy = self._get(self._url("public.article_detail", article_slug=self.article.slug))
        self.assertEqual(legacy.status_code, 301)
        self.assertTrue(legacy.location.endswith(f"/{self.category.slug}/{self.article.slug}"))

        wrong = self._get(f"/wrong-category/{self.article.slug}")
        self.assertEqual(wrong.status_code, 301)
        self.assertTrue(wrong.location.endswith(f"/{self.category.slug}/{self.article.slug}"))

    def test_missing_and_unpublished_public_content_return_404(self):
        self.assertEqual(self._get("/article/missing-slug").status_code, 404)
        self.assertEqual(self._get(f"/{self.category.slug}/{self.draft.slug}").status_code, 404)
        self.assertEqual(self._get("/category/missing-category").status_code, 404)

    def test_category_page_one_query_is_canonicalized_and_out_of_range_is_404(self):
        path = self._url("public.articles_by_category", category_slug=self.category.slug)
        page_one = self._get(path + "?page=1")
        self.assertEqual(page_one.status_code, 301)
        self.assertTrue(page_one.location.endswith(path))

        too_far = self._get(path + "?page=999")
        self.assertEqual(too_far.status_code, 404)

    def test_sitemap_contains_only_indexable_canonical_content(self):
        response = self._get(self._url("public.sitemap"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content_type.startswith("application/xml"))
        body = response.get_data(as_text=True)
        self.assertIn(f"/{self.category.slug}/{self.article.slug}", body)
        self.assertIn(f"/article/{self.orphan.slug}", body)
        self.assertIn("/category/history", body)
        self.assertNotIn("/category/empty-leaf", body)
        self.assertNotIn(self.draft.slug, body)
        self.assertIn("public, max-age=900", response.headers["Cache-Control"])

    def test_robots_blocks_internal_surfaces_without_exposing_admin_prefix(self):
        response = self._get(self._url("public.robots"))
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        admin_prefix = config.ADMIN_ROUTE_PREFIX.rstrip("/") + "/"
        self.assertNotIn(admin_prefix, body)
        self.assertIn("Disallow: /search/suggest", body)
        self.assertIn("Disallow: /special/track-view", body)
        self.assertIn("Sitemap:", body)
        self.assertIn("/sitemap.xml", body)
        self.assertIn("public, max-age=3600", response.headers["Cache-Control"])

    def test_admin_login_is_noindex_without_publishing_its_path_in_robots(self):
        response = self._get(config.ADMIN_ROUTE_PREFIX.rstrip("/") + "/login")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("X-Robots-Tag"),
            "noindex, nofollow, noarchive",
        )

    def test_article_keeps_search_console_and_webmaster_verification_meta(self):
        path = self._url(
            "public.article_detail_with_category",
            category_slug=self.category.slug,
            article_slug=self.article.slug,
        )
        response = self._get(path)
        body = response.get_data(as_text=True)
        self.assertEqual(body.count('name="google-site-verification"'), 1)
        self.assertEqual(body.count('name="yandex-verification"'), 1)
        self.assertIn('name="google-site-verification"', body)
        self.assertIn('name="yandex-verification"', body)

    def test_structured_search_has_one_noindex_robots_meta(self):
        response = self._get(self._url("public.search"))
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertEqual(body.count('name="robots"'), 1)
        self.assertIn('content="noindex, follow"', body)

    def test_empty_leaf_category_is_noindex_when_opened_directly(self):
        response = self._get(
            self._url("public.articles_by_category", category_slug=self.empty_leaf.slug)
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'noindex, follow', response.data)

    def test_category_robots_and_sitemap_share_visible_content_policy(self):
        from html.parser import HTMLParser
        from xml.etree import ElementTree

        class MetaParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.meta = {}
            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == "meta" and "name" in values:
                    self.meta[values["name"]] = values.get("content", "")

        cases = [
            (None, False), ("", False), ("   ", False),
            ("<p><br></p>", False), ("<p>&nbsp;&#160;</p>", False),
            ("<p>История прихода</p>", True),
        ]
        categories = [Category(name=f"Раздел {index}", slug=f"seo-case-{index}", description=description)
                      for index, (description, _) in enumerate(cases)]
        self.category.description = "<p>&nbsp;</p>"
        self.root.description = "<p><br></p>"
        # A category with only a draft must still be excluded.
        self.draft.category = categories[0]
        self.db.add_all(categories)
        self.db.commit()
        sitemap = ElementTree.fromstring(self._get(self._url("public.sitemap")).data)
        indexed = {node.text for node in sitemap.findall(".//{*}loc")}
        for category, expected in list(zip(categories, (value for _, value in cases))) + [
            (self.category, True), (self.root, True)
        ]:
            path = self._url("public.articles_by_category", category_slug=category.slug)
            parser = MetaParser()
            response = self._get(path)
            self.assertEqual(response.status_code, 200)
            parser.feed(response.get_data(as_text=True))
            with self.subTest(category=category.slug):
                self.assertTrue(parser.meta["description"].strip())
                self.assertEqual("noindex" not in parser.meta["robots"], expected)
                self.assertEqual(self.base_url + path in indexed, expected)


if __name__ == "__main__":
    unittest.main()

