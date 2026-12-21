import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from flask import Flask

from components.models.article import Article
from schemas.content import ArticleDirectoryItemSchema
from utils.seo import (
    article_public_path,
    canonical_redirect_target,
    canonical_request_url,
    public_url_for,
)
from views.public.article.views import ArticleDetail
from views.public.alphabetical_list.views import (
    build_alphabetical_groups,
    get_alphabetical_key,
)


class ArticleCanonicalUrlTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            PUBLIC_BASE_URL="https://genealogiya-i-cerkov.ru",
            CANONICAL_HOST_REDIRECT_ENABLED=True,
        )
        self.app.add_url_rule(
            "/",
            endpoint="public.home",
            view_func=lambda: "",
        )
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

    def test_absolute_public_urls_ignore_request_host_and_scheme(self):
        with self.app.test_request_context(
            "/?utm_source=test", base_url="http://www.genealogiya-i-cerkov.ru/"
        ):
            self.assertEqual(
                public_url_for("public.home"),
                "https://genealogiya-i-cerkov.ru/",
            )
            self.assertEqual(
                canonical_request_url(),
                "https://genealogiya-i-cerkov.ru/",
            )

    def test_www_redirect_preserves_path_and_query(self):
        with self.app.test_request_context(
            "/old/path?utm_source=test",
            base_url="https://www.genealogiya-i-cerkov.ru/",
        ):
            self.assertEqual(
                canonical_redirect_target(),
                "https://genealogiya-i-cerkov.ru/old/path?utm_source=test",
            )

    def test_forwarded_http_redirects_to_https(self):
        with self.app.test_request_context(
            "/", base_url="http://genealogiya-i-cerkov.ru/",
            headers={"X-Forwarded-Proto": "http"},
        ):
            self.assertEqual(
                canonical_redirect_target(),
                "https://genealogiya-i-cerkov.ru/",
            )

    def test_article_helper_uses_category_when_present(self):
        article = SimpleNamespace(
            slug="ivan-ivanov",
            category=SimpleNamespace(slug="protoierei"),
        )
        with self.app.test_request_context():
            self.assertEqual(article_public_path(article), "/protoierei/ivan-ivanov")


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


class SeoSurfaceTests(unittest.TestCase):
    def test_templates_do_not_derive_canonical_from_request_host(self):
        templates = (
            Path("templates/public/^core/base.html"),
            Path("templates/public/articles/detail.html"),
            Path("templates/public/articles/list.html"),
            Path("templates/public/alphabetical_list/index.html"),
        )
        for template in templates:
            source = template.read_text(encoding="utf-8")
            self.assertNotIn("request.base_url", source)
            self.assertNotIn("_external=True", source)

    def test_article_sharing_uses_canonical_url(self):
        detail = Path("templates/public/articles/detail.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("article_public_url(article)", detail)
        self.assertNotIn("request.url | urlencode", detail)
        self.assertNotIn("static/images/cover.jpg", detail)
        self.assertNotIn("static/images/logo.png", detail)

    def test_home_renders_dynamic_article_count_as_soft_odometer(self):
        home = Path("templates/public/home/index.html").read_text(encoding="utf-8")
        styles = Path("templates/public/home/style.css").read_text(encoding="utf-8")
        self.assertIn(
            'data-count="{{ articles_count }}" aria-label="{{ articles_count }}">{{ articles_count }}</span>',
            home,
        )
        self.assertNotIn("1481", home)
        self.assertIn("Number.parseInt(el.dataset.count, 10)", home)
        self.assertIn("new Intl.NumberFormat('ru-RU')", home)
        self.assertIn("if (!/\\d/.test(char))", home)
        self.assertIn("const steps = 10 + targetDigit", home)
        self.assertIn("Element.prototype.animate", home)
        self.assertIn("roller.strip.animate(", home)
        self.assertIn("cubic-bezier(0.16, 1, 0.3, 1)", home)
        self.assertIn("requestAnimationFrame", home)
        self.assertIn("article-count__digit", styles)
        self.assertIn("font-variant-numeric: tabular-nums lining-nums", styles)
        self.assertIn("will-change: transform", styles)

    def test_empty_leaf_categories_are_noindex_and_not_invited_by_sitemap(self):
        category = Path("templates/public/articles/list.html").read_text(
            encoding="utf-8"
        )
        sitemap_view = Path("views/public/SEO/views.py").read_text(encoding="utf-8")
        self.assertIn("noindex, follow", category)
        self.assertIn("category_is_indexable(", category)
        self.assertIn("category_is_indexable(", sitemap_view)
        self.assertIn("category.id in parent_ids", sitemap_view)

    def test_sitemap_uses_canonical_helpers_and_real_lastmod(self):
        sitemap_view = Path("views/public/SEO/views.py").read_text(encoding="utf-8")
        sitemap = Path("templates/public/sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("public_url_for", sitemap_view)
        self.assertIn("article_public_url", sitemap_view)
        self.assertNotIn("datetime.now", sitemap_view)
        self.assertNotIn("changefreq", sitemap)
        self.assertNotIn("priority", sitemap)

    def test_error_pages_are_explicitly_noindex(self):
        not_found = Path("templates/public/errors/404.html").read_text(encoding="utf-8")
        server_error = Path("templates/public/errors/500.html").read_text(encoding="utf-8")
        self.assertIn("noindex, follow", not_found)
        self.assertIn("noindex, nofollow", server_error)

    def test_search_uses_single_shared_noindex_robots_meta(self):
        base = Path("templates/public/^core/base.html").read_text(encoding="utf-8")
        search = Path("templates/public/search/index.html").read_text(encoding="utf-8")
        self.assertEqual(base.count('<meta name="robots"'), 1)
        self.assertNotIn('<meta name="robots"', search)
        self.assertIn("{% block meta_robots %}noindex, follow{% endblock %}", search)

    def test_indexable_pages_allow_full_search_and_ai_previews(self):
        base = Path("templates/public/^core/base.html").read_text(encoding="utf-8")
        self.assertIn("max-image-preview:large", base)
        self.assertIn("max-snippet:-1", base)
        self.assertIn("max-video-preview:-1", base)

    def test_public_and_admin_use_versioned_favicon_urls(self):
        public_base = Path("templates/public/^core/base.html").read_text(
            encoding="utf-8"
        )
        admin_base = Path("templates/admin/^core/base.html").read_text(
            encoding="utf-8"
        )
        for source in (public_base, admin_base):
            self.assertIn("favicon-v2.ico", source)
            self.assertIn("favicon-v2-64x64.png", source)
            self.assertNotIn("filename='icons/favicon.ico'", source)

    def test_only_immediately_used_playfair_weight_is_preloaded(self):
        base = Path("templates/public/^core/base.html").read_text(encoding="utf-8")
        self.assertNotIn("PlayfairDisplay-Regular.woff2') }}\" as=\"font\"", base)
        self.assertIn("PlayfairDisplay-Bold.woff2", base)

    def test_verification_meta_is_outside_overridable_page_meta(self):
        base = Path("templates/public/^core/base.html").read_text(encoding="utf-8")
        google = base.index('name="google-site-verification"')
        yandex = base.index('name="yandex-verification"')
        meta_block = base.index("{% block meta %}")
        self.assertLess(google, meta_block)
        self.assertLess(yandex, meta_block)
        self.assertIn("config.GOOGLE_SITE_VERIFICATION", base)
        self.assertIn("config.YANDEX_SITE_VERIFICATION", base)

    def test_article_structured_data_matches_visible_person_author_and_breadcrumbs(self):
        detail = Path("templates/public/articles/detail.html").read_text(encoding="utf-8")
        breadcrumbs = Path("templates/public/^macros/breadcrumbs/index.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("'Person' if article_author_name", detail)
        self.assertIn("author_name|trim|tojson", detail)
        self.assertIn('"inLanguage": "ru"', detail)
        self.assertIn('"isAccessibleForFree": true', detail)
        self.assertIn("render_breadcrumbs_jsonld", detail)
        self.assertIn('"@type": "BreadcrumbList"', breadcrumbs)

    def test_entity_template_sets_document_title_for_base_template(self):
        entity = Path("templates/public/entities/detail.html").read_text(encoding="utf-8")
        self.assertIn(
            "{% set title = entity.canonical_name ~ ' — ' ~ kind_label %}",
            entity,
        )
        self.assertNotIn("{% block title %}", entity)
        self.assertIn("entity_schema|tojson", entity)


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

