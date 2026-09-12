import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from flask import Flask

from components.models.article import Article
from schemas.content import ArticleDirectoryItemSchema
from views.public.article.views import ArticleDetail
from views.public.alphabetical_list.views import (
    build_alphabetical_groups,
    get_alphabetical_key,
)


class ArticleCanonicalUrlTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.add_url_rule(
            "/<category_slug>/<article_slug>",
            endpoint="public.article_detail_with_category",
            view_func=lambda category_slug, article_slug: "",
        )
        self.app.add_url_rule(
            "/article/<article_slug>",
            endpoint="public.article_detail",
            view_func=lambda article_slug: "",
        )

    def test_old_category_path_differs_from_current_canonical_path(self):
        article = SimpleNamespace(
            slug="vvedenskaya-tserkov-s-eletskoy-lazovki",
            category=SimpleNamespace(slug="khramy-zadonskogo-uezda"),
        )
        view = ArticleDetail()

        with self.app.test_request_context():
            canonical = view._get_canonical_url(article)
            historical = view._get_current_url(
                "3-y-okrug-zadonskogo-uezda",
                article.slug,
            )

        self.assertEqual(
            canonical,
            "/khramy-zadonskogo-uezda/vvedenskaya-tserkov-s-eletskoy-lazovki",
        )
        self.assertNotEqual(historical, canonical)

    def test_published_article_lookup_does_not_join_or_filter_by_category(self):
        expected = object()
        query = MagicMock()
        query.options.return_value = query
        query.filter.return_value = query
        query.first.return_value = expected
        db_session = MagicMock()
        db_session.query.return_value = query

        result = Article.get_published_by_slug(db_session, "article-slug")

        self.assertIs(result, expected)
        query.join.assert_not_called()


class MetaDescriptionTemplateTests(unittest.TestCase):
    def test_public_templates_have_one_global_description_tag(self):
        templates = Path("templates/public")
        base = (templates / "^core" / "base.html").read_text(encoding="utf-8")

        self.assertEqual(base.count('<meta name="description"'), 1)
        self.assertIn("block meta_description", base)

        child_templates = (
            templates / "articles" / "detail.html",
            templates / "articles" / "list.html",
            templates / "alphabetical_list" / "index.html",
        )
        for template in child_templates:
            source = template.read_text(encoding="utf-8")
            self.assertNotIn('<meta name="description"', source)
            self.assertIn("block meta_description", source)


class AlphabeticalNavigationTests(unittest.TestCase):
    def test_alphabetical_view_passes_category_menu_to_public_header(self):
        source = Path(
            "views/public/alphabetical_list/views.py"
        ).read_text(encoding="utf-8")

        self.assertIn("get_public_category_tree", source)
        self.assertIn("nav_categories=get_public_category_tree", source)

    def test_service_prefixes_do_not_define_the_index_letter(self):
        self.assertEqual(get_alphabetical_key("Митрополит Сергий"), "С")
        self.assertEqual(get_alphabetical_key("Храм в честь Казанской иконы"), "К")
        self.assertEqual(get_alphabetical_key("Собор во имя св. ап. Петра"), "П")
        self.assertEqual(get_alphabetical_key("Храма святого Николая"), "Н")
        self.assertEqual(get_alphabetical_key("Протоиерея Александра Иванова"), "А")
        self.assertEqual(get_alphabetical_key("123"), "#")

    def test_groups_use_russian_alphabet_order_and_keep_other_titles(self):
        articles = [
            ArticleDirectoryItemSchema(title="Ёлкин", slug="yo"),
            ArticleDirectoryItemSchema(title="123", slug="other"),
            ArticleDirectoryItemSchema(title="Евгений", slug="e"),
        ]

        groups = build_alphabetical_groups(articles)

        self.assertEqual([group["letter"] for group in groups], ["Е", "Ё", "#"])
        self.assertEqual(groups[-1]["label"], "Прочее")

    def test_alphabetical_template_has_local_filter_and_external_styles(self):
        template = Path("templates/public/alphabetical_list/index.html").read_text(
            encoding="utf-8"
        )
        styles = Path("templates/public/styles.css").read_text(encoding="utf-8")

        self.assertIn('id="alphabetical-filter"', template)
        self.assertIn('aria-live="polite"', template)
        self.assertIn("public/alphabetical_list/style.css", styles)
        self.assertNotIn("<style>", template)


class SearchFeedbackTests(unittest.TestCase):
    def test_ajax_search_exposes_loading_empty_and_error_states(self):
        template = Path("templates/public/^macros/search/index.html").read_text(
            encoding="utf-8"
        )
        styles = Path("templates/public/^macros/search/style.css").read_text(
            encoding="utf-8"
        )

        self.assertIn('aria-busy="false"', template)
        self.assertIn("renderStatus('Ищем…', 'loading')", template)
        self.assertIn("renderStatus('Ничего не найдено', 'empty')", template)
        self.assertIn("Не удалось выполнить поиск. Попробуйте ещё раз.", template)
        self.assertIn("search-status__spinner", styles)
        self.assertIn("@keyframes search-spinner", styles)


if __name__ == "__main__":
    unittest.main()
