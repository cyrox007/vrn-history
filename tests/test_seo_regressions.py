import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from flask import Flask

from components.models.article import Article
from views.public.article.views import ArticleDetail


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

        self.assertIn("get_category_tree_with_session", source)
        self.assertIn("'nav_categories':", source)


if __name__ == "__main__":
    unittest.main()
