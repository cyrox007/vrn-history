import unittest
from contextlib import ExitStack
from datetime import date, datetime
from unittest.mock import patch

from flask import url_for
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, ArticleCitation, Category, ResearchSource, User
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

    def test_home_research_start_links_use_existing_public_routes(self):
        from bs4 import BeautifulSoup

        response = self._get(self._url("public.home"))
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.data, "html.parser")
        block = soup.select_one('section[aria-labelledby="research-start-title"]')
        self.assertIsNotNone(block)
        self.assertEqual(block.h2.get_text(strip=True), "С чего начать исследование")
        links = block.select("a[href]")
        expected = (
            ("Найти человека", "public.alphabetical"),
            ("Найти храм и приход", "public.historical_map"),
            ("Изучить исторический источник", "public.source_catalog"),
        )
        self.assertEqual(len(links), len(expected))
        for link, (label, endpoint) in zip(links, expected):
            self.assertEqual(link.get_text(strip=True), label)
            self.assertEqual(link["href"], self._url(endpoint))
            self.assertEqual(self._get(link["href"]).status_code, 200)
        self.assertEqual(block.select("form,input"), [])
        # The full-width hero precedes the original centered content wrapper;
        # the research links remain its first section, immediately before news.
        content = soup.select_one("main.home-main > .home-content")
        self.assertIsNotNone(content)
        self.assertIs(block.parent, content)
        self.assertIs(content.find("section", recursive=False), block)
        hero = content.find_previous_sibling("section")
        self.assertIsNotNone(hero)
        self.assertEqual(hero.get("class"), ["hero"])
        self.assertIn("latest-articles", block.find_next_sibling("section")["class"])
        self.assertIsNotNone(soup.select_one("#calendar-today-title"))
        self.assertEqual(len(soup.select("h1")), 1)
        self.assertEqual(soup.select_one('link[rel="canonical"]')["href"], self.base_url + "/")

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
        # Ни дата генерации, ни дата редакции статьи не доказывают дату
        # всей страницы после удаления независимо изменяемого свидетельства.
        from xml.etree import ElementTree
        self.assertFalse(ElementTree.fromstring(response.data).findall(".//{*}lastmod"))

    def test_sitemap_source_urls_match_anonymous_canonical_and_revocation(self):
        from xml.etree import ElementTree
        from uuid import uuid4

        visible = ResearchSource(title="Открытый источник", source_type="archive", fingerprint=uuid4().hex)
        hidden = ResearchSource(title="Закрытый источник", source_type="archive", fingerprint=uuid4().hex)
        citation = ArticleCitation(article=self.article, source=visible)
        self.db.add_all([citation, ArticleCitation(article=self.draft, source=hidden)])
        self.db.commit()
        visible_url = self._url("public.source_detail", source_id=visible.id)
        hidden_url = self._url("public.source_detail", source_id=hidden.id)
        catalog_url = self._url("public.source_catalog")
        def urls():
            root = ElementTree.fromstring(self._get(self._url("public.sitemap")).data)
            result = [node.text for node in root.findall(".//{*}loc")]
            self.assertEqual(len(result), len(set(result)))
            return result
        before = urls()
        self.assertIn(self.base_url + catalog_url, before)
        self.assertIn(self.base_url + visible_url, before)
        self.assertNotIn(self.base_url + hidden_url, before)
        for path in (catalog_url, visible_url):
            response = self._get(path)
            self.assertEqual(200, response.status_code)
            self.assertIn(f'rel="canonical" href="{self.base_url + path}"', response.get_data(as_text=True))
        self.assertEqual(404, self._get(hidden_url).status_code)
        from bs4 import BeautifulSoup
        import json
        def schema(path):
            doc = BeautifulSoup(self._get(path).data, "html.parser")
            return [json.loads(node.string) for node in doc.select('script[type="application/ld+json"]')]
        listing = schema(catalog_url)[0]
        self.assertEqual("CollectionPage", listing["@type"])
        self.assertEqual([self.base_url + visible_url], [row["url"] for row in listing["mainEntity"]["itemListElement"]])
        self.assertEqual([], schema(catalog_url + "?q=Открытый"))
        source = schema(visible_url)[0]
        self.assertEqual("CreativeWork", source["@type"])
        self.assertEqual(self.base_url + visible_url, source["url"])
        self.assertEqual(self.base_url + f"/{self.category.slug}/{self.article.slug}", source["subjectOf"][0]["url"])
        for path in (catalog_url, visible_url):
            response = self._get(path + "?page=1")
            self.assertEqual(301, response.status_code)
            self.assertTrue(response.location.endswith(path))
        article_id = self.article.id
        article_before = (self.article.created_at, self.article.updated_at, self.article.content)
        self.db.delete(citation)
        self.db.commit()
        self.assertNotIn(self.base_url + visible_url, urls())
        persisted = self.db.get(Article, article_id)
        self.assertEqual(article_before, (persisted.created_at, persisted.updated_at, persisted.content))
        self.assertEqual(404, self._get(visible_url).status_code)

    def test_source_pagination_canonical_robots_and_structured_data(self):
        from bs4 import BeautifulSoup
        from uuid import uuid4
        import json
        shared = ResearchSource(title="Источник общий", source_type="archive", fingerprint=uuid4().hex)
        self.db.add(shared)
        for i in range(25):
            source = ResearchSource(title=f"Источник {i:02}", source_type="archive", fingerprint=uuid4().hex)
            article = Article(title=f"Публикация {i:02}", slug=f"seo-paged-{i}", content="<p>Текст</p>",
                              status="published", author=self.author)
            self.db.add_all([ArticleCitation(article=article, source=source),
                             ArticleCitation(article=article, source=shared)])
        self.db.commit()
        catalog = self._url("public.source_catalog")
        detail = self._url("public.source_detail", source_id=shared.id)
        def page(path, query, expected, robots):
            response = self._get(path + query)
            self.assertEqual(response.status_code, 200)
            soup = BeautifulSoup(response.data, "html.parser")
            self.assertEqual([self.base_url + expected], [r["href"] for r in soup.select('link[rel="canonical"]')])
            self.assertTrue(soup.select_one('meta[name="robots"]')["content"].startswith(robots))
            self.assertEqual(self.base_url + expected, soup.select_one('meta[property="og:url"]')["content"])
            return [json.loads(node.string) for node in soup.select('script[type="application/ld+json"]')]
        catalog_schema = page(catalog, "?page=2", catalog + "?page=2", "index")[0]
        self.assertEqual([25, 26], [r["position"] for r in catalog_schema["mainEntity"]["itemListElement"]])
        detail_schema = page(detail, "?page=2", detail + "?page=2", "index")[0]
        self.assertEqual(5, len(detail_schema["subjectOf"]))
        self.assertEqual([], page(catalog, "?q=Источник", catalog, "noindex"))
        self.assertEqual(404, self._get(catalog + "?page=99").status_code)
        self.assertEqual(404, self._get(detail + "?page=99").status_code)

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

    def test_article_snippets_normalize_nested_blocks_without_leaking_hidden_markup(self):
        from bs4 import BeautifulSoup
        import json
        self.article.content = (
            '<div><p>Родился в 1871 году.</p><div><h2>Служение:</h2>'
            '<p>Иерей&nbsp;<strong>в храме.</strong><br>Священник</p></div></div>'
            '<script>PRIVATE_SCRIPT</script><style>PRIVATE_STYLE</style>'
            '<span hidden>PRIVATE_HIDDEN</span><div aria-hidden="true">PRIVATE_ARIA</div>'
            '<div style="display: none">PRIVATE_CSS</div>'
        )
        self.db.commit()
        original = (self.article.content, self.article.created_at, self.article.updated_at, self.article.author_id)
        path = self._url("public.article_detail_with_category", category_slug=self.category.slug, article_slug=self.article.slug)
        response = self._get(path + "?utm_source=test")
        self.assertEqual(200, response.status_code)
        doc = BeautifulSoup(response.data, "html.parser")
        description = doc.select_one('meta[name=description]')["content"]
        self.assertEqual("Иерей Иван Петров. Духовенство. Родился в 1871 году. Служение: Иерей в храме. Священник", description)
        self.assertEqual(1, len(doc.select('meta[name=description]')))
        self.assertEqual(description, doc.select_one('meta[property="og:description"]')["content"])
        schema = next(x for x in map(lambda node:json.loads(node.string),doc.select('script[type="application/ld+json"]')) if x["@type"]=="Article")
        self.assertEqual(description,schema["description"])
        self.assertEqual(self.base_url+path,doc.select_one('link[rel=canonical]')["href"])
        self.assertEqual(self.base_url+path,doc.select_one('meta[property="og:url"]')["content"])
        self.assertEqual(self.base_url+path,schema["mainEntityOfPage"]["@id"])
        self.assertEqual(original[1].isoformat(),schema["datePublished"])
        self.assertEqual(original[2].isoformat(),schema["dateModified"])
        self.assertEqual("Иван Петров",schema["author"]["name"])
        self.assertEqual(original,(self.article.content,self.article.created_at,self.article.updated_at,self.article.author_id))
        cards=BeautifulSoup(self._get(self._url("public.articles_by_category",category_slug=self.category.slug)).data,"html.parser")
        card=cards.select_one('.article-card-body p')
        self.assertEqual("Родился в 1871 году. Служение: Иерей в храме. Священник",card.get_text(strip=True))
        self.assertEqual(404,self._get(f"/{self.category.slug}/{self.draft.slug}").status_code)

    def test_article_snippets_preserve_inline_words_years_and_punctuation(self):
        from bs4 import BeautifulSoup
        import json
        self.article.content = (
            '<div><p>Воро<strong>неж</strong> — 189<span>9</span> год.</p>'
            '<p><strong>Петров</strong>, иерей<br>Служение&nbsp;<em>в храме</em>.</p></div>'
            '<span hidden>PRIVATE_INLINE</span>'
        )
        self.db.commit()
        expected = "Воронеж — 1899 год. Петров, иерей Служение в храме."
        path = self._url("public.article_detail_with_category", category_slug=self.category.slug, article_slug=self.article.slug)
        doc = BeautifulSoup(self._get(path).data, "html.parser")
        description = "Иерей Иван Петров. Духовенство. " + expected
        self.assertEqual(description, doc.select_one('meta[name=description]')["content"])
        self.assertEqual(description, doc.select_one('meta[property="og:description"]')["content"])
        schema = next(x for x in map(lambda node:json.loads(node.string),doc.select('script[type="application/ld+json"]')) if x["@type"]=="Article")
        self.assertEqual(description, schema["description"])
        cards = BeautifulSoup(self._get(self._url("public.articles_by_category", category_slug=self.category.slug)).data, "html.parser")
        self.assertEqual(expected, cards.select_one('.article-card-body p').get_text(strip=True))

    def test_empty_article_body_falls_back_to_public_title_without_extra_punctuation(self):
        from bs4 import BeautifulSoup
        import json
        self.article.content="<div> &nbsp;<br> </div><span hidden>NOT_VISIBLE</span>"
        self.orphan.content="<!-- no text --><p><br></p>"
        self.db.commit()
        for path,expected in ((f"/{self.category.slug}/{self.article.slug}","Иерей Иван Петров. Духовенство"),(f"/article/{self.orphan.slug}","Материал без раздела")):
            with self.subTest(path=path):
                doc=BeautifulSoup(self._get(path).data,"html.parser")
                self.assertEqual(expected,doc.select_one('meta[name=description]')["content"])
                self.assertEqual(expected,doc.select_one('meta[property="og:description"]')["content"])
                schema=next(x for x in map(lambda node:json.loads(node.string),doc.select('script[type="application/ld+json"]')) if x["@type"]=="Article")
                self.assertEqual(expected,schema["description"])

    def test_source_description_remains_plain_public_reference(self):
        from bs4 import BeautifulSoup
        from uuid import uuid4
        import json
        source=ResearchSource(title="История   <села>\nПетрово",source_type="archive",fingerprint=uuid4().hex)
        self.db.add(ArticleCitation(article=self.article,source=source));self.db.commit()
        path=self._url("public.source_detail",source_id=source.id)
        doc=BeautifulSoup(self._get(path).data,"html.parser")
        description=doc.select_one('meta[name=description]')["content"]
        self.assertIn("История <села> Петрово",description)
        self.assertEqual(description,doc.select_one('meta[property="og:description"]')["content"])
        self.assertEqual(description,json.loads(doc.select_one('script[type="application/ld+json"]').string)["description"])
        self.assertEqual(self.base_url+path,doc.select_one('link[rel=canonical]')["href"])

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

