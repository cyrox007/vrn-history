from datetime import date, datetime
from types import SimpleNamespace
import json
import unittest

from bs4 import BeautifulSoup
from components.models.research import ArticleSource
from schemas.content import ArticleCitationSchema, ArticleSourceSchema
from services.bibliographic_formatter import (
    article_bibliography, article_reference, format_author_name, format_reference, source_reference,
)
from services.research_data import sync_article_research
import test_public_routes_runtime as public_tests
from test_research_sources import payload, source
from test_article_footnotes import citation, marker


def ref_source(id, **fields):
    return ArticleSourceSchema(id=id, **({"title": "Хроника"} | fields))


class FormatTests(unittest.TestCase):
    def test_primary_examples_and_incomplete_data(self):
        cases = (
            (dict(title="Послужной список", archive_code="ГАВО. Ф. 1. Оп. 2. Д. 3.", pages="Л. 6 об."),
             "Послужной список // ГАВО. Ф. 1. Оп. 2. Д. 3. Л. 6 об."),
            (dict(title="ГАВО", archive_code="ГАВО. Ф. 1."), "ГАВО. Ф. 1."),
            (dict(title="Материалы для истории епархии", year=1899, pages="18–20"),
             "Материалы для истории епархии. 1899. С. 18–20."),
            (dict(title="Хроника", publication="Воронежские епархиальные ведомости", year=1901,
                  issue="17. Ч. офиц.", pages="314"),
             "Хроника // Воронежские епархиальные ведомости. 1901. № 17. Ч. офиц. С. 314."),
            (dict(title="Электронный каталог", publication="Государственный архив",
                  url="https://example.test/catalog"),
             "Электронный каталог // Государственный архив. URL: https://example.test/catalog."),
            (dict(title="Запись о приходе"), "Запись о приходе."),
            (dict(title="Ведомости", publication="Ведомости", issue="Приложение", pages="л. 4 об."),
             "Ведомости. Приложение. л. 4 об."),
        )
        for params, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(format_reference(**params).text, expected)

    def test_short_keeps_locator_and_identifiers_without_printing_url_twice(self):
        source = ref_source(1, publication="ВорЕВ", publication_year=1901, issue="№ 2. Приложение",
                            url="https://example.test/Scan?folio=A")
        short = source_reference(source, pages="7", short=True)
        self.assertEqual(short.text, "Хроника // ВорЕВ. 1901. № 2. Приложение. С. 7.")
        self.assertEqual(short.url, source.url)
        self.assertIn("URL: https://example.test/Scan?folio=A.", source_reference(source, pages="7").text)
        for address in ("javascript:alert(1)", "file:///etc/none", "https://[bad", "https://user@example.test/a",
                        "https://example.test/a b", "https://example.test\\a"):
            self.assertIsNone(format_reference(title="Текст", url=address).url)

    def test_article_author_rank_monastic_missing_and_explicit_dates(self):
        def article(author):
            return SimpleNamespace(
                author=SimpleNamespace(user_data=author) if author is not None else None,
                title="О приходской истории", created_at=datetime(2024, 3, 2),
                updated_at=datetime(2025, 6, 8),
            )

        url = "https://example.test/history/article"
        a = article({"firstname": "Ёлпидий", "middlename": "Іоаннович", "surname": "Орлов",
                     "church_rank": "priest"})
        b = article({"firstname": "Алексий", "surname": "Петров", "is_monk": True, "church_rank": "hieromonk"})
        self.assertEqual(format_author_name(a.author, bibliographic=True), "Орлов Ё. І., иер.")
        self.assertEqual(format_author_name(b.author, bibliographic=True), "Алексий (Петров), иером.")
        self.assertEqual(format_author_name(article({"firstname": "Іона", "is_monk": True}).author), "Іона")
        self.assertEqual(format_author_name(article({"church_rank": "priest"}).author), "")
        values = [article_reference(item, url, date(2026, 12, 21)).text for item in (a, b, article(None))]
        self.assertEqual(values[2], "О приходской истории // Церковная генеалогия. 02.03.2024. "
                                    "URL: https://example.test/history/article (дата обращения: 21.12.2026).")
        self.assertTrue(values[0].startswith("Орлов Ё. І., иер. О приходской истории"))
        self.assertTrue(values[1].startswith("Алексий (Петров), иером. О приходской истории"))
        self.assertNotIn("08.06.2025", values[1])

    def test_full_and_bibliographic_author_forms(self):
        conventional = {"firstname": " Александр ", "middlename": "  Иванович ", "surname": " Петров "}
        cases = (
            (conventional, "Александр Иванович Петров", "Петров А. И."),
            (conventional | {"church_rank": "priest"}, "Александр Иванович Петров, иер.", "Петров А. И., иер."),
            (conventional | {"middlename": None}, "Александр Петров", "Петров А."),
            (conventional | {"surname": None}, "Александр Иванович", "Александр Иванович"),
            ({"surname": "Петров"}, "Петров", "Петров"),
            ({"firstname": "Алексий", "middlename": "Иванович", "surname": "Петров",
              "is_monk": True, "church_rank": "hieromonk"}, "Алексий (Петров), иером.", "Алексий (Петров), иером."),
            ({"firstname": "Иона", "is_monk": True, "church_rank": "monk"}, "Иона, монах", "Иона, монах"),
            ({"firstname": "Иона", "church_rank": " неизвестный сан "}, "Иона, неизвестный сан", "Иона, неизвестный сан"),
            ({"firstname": " ", "church_rank": "monk", "is_monk": True}, "", ""),
            ({}, "", ""),
            (None, "", ""),
        )
        for profile, full, bibliography in cases:
            with self.subTest(profile=profile):
                author = SimpleNamespace(user_data=profile) if profile is not None else None
                self.assertEqual(format_author_name(author), full)
                self.assertEqual(format_author_name(author, bibliographic=True), bibliography)

    def test_deduplicates_identity_not_edition_part_or_files_and_keeps_locators(self):
        first = ref_source(101, publication="ВорЕВ", publication_year=1901, issue="17. Ч. офиц.",
                           url="https://example.test/Scan")
        different_file = first.model_copy(update={"id": 102, "url": "https://example.test/scan"})
        supplement = first.model_copy(update={"id": 103, "issue": "17. Приложение"})
        edition = first.model_copy(update={"id": 104, "publication_year": 1902})
        rows = [ArticleCitationSchema(citation_key=str(i), source=src, pages=pages, note=note)
                for i, (src, pages, note) in enumerate((
                    (first, "1", "Первый лист"), (first, "2", "Второй лист"),
                    (different_file, "1", None), (supplement, "1", None), (edition, "1", None),
                ))]
        mirror = first.model_copy(update={"id": 1, "pages": "1", "note": "Первый лист"})
        old = ref_source(2, title="Запись о приходе", note="Нет годовых сведений")
        another = old.model_copy(update={"id": 3})
        bibliography = article_bibliography([mirror, old, another], rows)
        self.assertEqual(len(bibliography), 6)
        self.assertEqual(list(bibliography[0].locators), [("С. 1", "Первый лист"), ("С. 2", "Второй лист")])
        self.assertEqual({row.reference.url for row in bibliography if row.reference.url},
                         {"https://example.test/Scan", "https://example.test/scan"})
        self.assertTrue(any("17. Приложение" in row.reference.text for row in bibliography))
        self.assertTrue(any("1902" in row.reference.text for row in bibliography))


class BibliographyRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_tests.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_tests.PublicRouteRuntimeTests(
            methodName="test_home_category_article_and_alphabetical_pages_render"
        )
        self.fixture.setUp()

    def tearDown(self):
        self.fixture.tearDown()

    def page(self, article):
        path = self.fixture._url("public.article_detail_with_category",
                                 category_slug=article.category.slug, article_slug=article.slug)
        result = self.fixture._get(path)
        self.assertEqual(result.status_code, 200)
        return BeautifulSoup(result.get_data(as_text=True), "html.parser")

    def test_visible_full_author_matches_json_ld_and_not_bibliographic_author(self):
        article = self.fixture.article
        article.author.user_data = {
            "firstname": "Александр", "middlename": "Иванович", "surname": "Петров",
            "church_rank": "priest",
        }
        self.fixture.db.commit()
        soup = self.page(article)
        visible = soup.select_one(".article__author").get_text(" ", strip=True)
        data = [json.loads(node.string) for node in soup.select('script[type="application/ld+json"]')]
        structured = next(item for item in data if isinstance(item, dict) and item.get("@type") == "Article")
        self.assertEqual(visible, "Автор: Александр Иванович Петров, иер.")
        self.assertEqual(structured["author"], {"@type": "Person", "name": visible.removeprefix("Автор: ")})
        citation = soup.select_one("#article-citation-text").get_text()
        self.assertTrue(citation.startswith("Петров А. И., иер. " + article.title))
        self.assertNotIn("Иванович", citation)

    def test_old_legacy_article_and_article_without_sources_are_read_only(self):
        article = self.fixture.article
        article.author = None
        before = article.content
        legacy = ArticleSource(title="Документ <em>не разметка</em>", archive_code="ГАВО. Ф. 1.",
                               note="Старая подпись", pages="Л. 7 об.", position=0)
        article.sources.append(legacy)
        self.fixture.db.commit()
        soup = self.page(article)
        section = soup.select_one("#sources-heading").parent
        self.assertIn("Документ <em>не разметка</em>", section.get_text())
        self.assertIsNone(section.select_one("em"))
        self.assertIn("Л. 7 об.", section.get_text())
        self.assertIsNone(soup.select_one("#footnotes-heading"))
        quote = soup.select_one("#article-citation-text").get_text()
        self.assertTrue(quote.startswith(article.title + " // Церковная генеалогия"))
        self.assertIn("01.01.2026", quote)
        self.assertIn(self.fixture.base_url + "/clergy/ivan-petrov", quote)
        self.assertEqual(article.content, before)
        self.assertEqual(article.citations, [])
        self.assertEqual(article.sources[0].id, legacy.id)
        self.assertIsNotNone(soup.select_one("[data-citation-copy][hidden]"))
        blank = self.fixture.orphan
        visible = BeautifulSoup(self.fixture._get(
            self.fixture._url("public.article_detail", article_slug=blank.slug)
        ).get_data(as_text=True), "html.parser")
        self.assertIn("Материал без раздела", visible.select_one("h1").get_text())
        self.assertIsNone(visible.select_one("#sources-heading, #footnotes-heading"))
        self.assertIsNotNone(visible.select_one("#article-citation-text"))

    def test_copy_scope_and_active_citation_template_are_public_only(self):
        from services.citation_templates import publish_version
        publish_version(self.fixture.db, name="Проверка", pattern="{title} — {url}",
                        author="CI", base_version=0)
        self.fixture.db.commit()
        article = self.fixture.article
        visible = self.page(article)
        body = visible.select_one("[data-article-copy-body]")
        citation = visible.select_one("#article-citation-text")
        self.assertIn("Подробная биография", body.get_text())
        self.assertFalse(body.select("[data-article-citation]"))
        self.assertEqual(citation.get_text(), article.title + " — " + self.fixture.base_url + "/clergy/ivan-petrov")
        self.assertEqual(len(visible.select('script[src$="/js/article-citation-copy.js"]')), 1)
        for path in ("/", "/clergy/draft-public"):
            response = self.fixture._get(path)
            page = BeautifulSoup(response.data, "html.parser")
            self.assertIsNone(page.select_one("[data-article-copy-body]"))
            self.assertIsNone(page.select_one('script[src$="/js/article-citation-copy.js"]'))

    def test_processed_citations_share_sources_but_keep_note_anchors_and_locators(self):
        article = self.fixture.article
        base = {**source(), "title": "Издание <b>текст</b>", "issue": "17. Ч. офиц."}
        first, second = citation(**(base | {"pages": "1"})), citation(**(base | {"pages": "2"}))
        article.content = "<p>" + marker(first) + marker(second) + marker(first) + "</p>"
        sync_article_research(self.fixture.db, article, payload(first, second))
        self.fixture.db.commit()
        original = article.content
        soup = self.page(article)
        self.assertEqual([link["href"] for link in soup.select(".article-footnote > a")],
                         ["#footnote-1", "#footnote-2", "#footnote-1"])
        self.assertIn("С. 1.", soup.select_one("#footnote-1").get_text())
        self.assertIn("С. 2.", soup.select_one("#footnote-2").get_text())
        self.assertIn("С. 2.", soup.select_one("#footnote-ref-2-1-preview").get_text())
        self.assertEqual(len(soup.select("#footnote-1 a[href^='#footnote-ref-1-']")), 2)
        self.assertEqual(len(soup.select("[aria-labelledby=sources-heading] > ol > li")), 1)
        self.assertIsNone(soup.select_one(".article-reference b"))
        self.assertEqual(article.content, original)
        self.assertEqual([item.citation_key for item in article.citations],
                         [first["citation_key"], second["citation_key"]])
