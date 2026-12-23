import unittest

from app import create_app


class RouteContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.rules = {rule.endpoint: rule for rule in cls.app.url_map.iter_rules()}

    def assert_methods(self, endpoint, required=(), forbidden=()):
        self.assertIn(endpoint, self.rules)
        methods = self.rules[endpoint].methods
        for method in required:
            self.assertIn(method, methods, f"{endpoint} must allow {method}: {methods}")
        for method in forbidden:
            self.assertNotIn(method, methods, f"{endpoint} must reject {method}: {methods}")

    def test_public_read_routes_are_get_only(self):
        for endpoint in (
            "public.home",
            "public.article_detail",
            "public.article_detail_with_category",
            "public.articles_by_category",
            "public.search_suggest",
            "public.alphabetical",
            "public.sitemap",
            "public.robots",
        ):
            with self.subTest(endpoint=endpoint):
                self.assert_methods(endpoint, required=("GET",), forbidden=("POST",))

    def test_destructive_admin_routes_are_post_only(self):
        for endpoint in (
            "auth.logout",
            "admin.articles_delete",
            "admin.categories_delete",
            "admin.user_delete",
            "admin.user_block",
            "admin.user_unblock",
            "admin.user_change_password",
        ):
            with self.subTest(endpoint=endpoint):
                self.assert_methods(endpoint, required=("POST",), forbidden=("GET",))

    def test_editor_routes_keep_expected_methods(self):
        for endpoint in (
            "auth.change_password",
            "admin.articles_create",
            "admin.articles_edit",
            "admin.categories_create",
            "admin.categories_edit",
        ):
            with self.subTest(endpoint=endpoint):
                self.assert_methods(endpoint, required=("GET", "POST"))

    def test_tracking_is_post_only_and_reindex_has_read_progress_endpoint(self):
        self.assert_methods("public.track_view", required=("POST",), forbidden=("GET",))
        self.assert_methods("admin.reindex", required=("GET", "POST"))
        self.assert_methods("admin.reindex_progress", required=("GET",), forbidden=("POST",))

    def test_static_route_is_not_shadowed_by_public_article_route(self):
        static_rule = self.rules["static"]
        article_rule = self.rules["public.article_detail_with_category"]
        self.assertEqual(static_rule.rule, "/static/<path:filename>")
        self.assertEqual(article_rule.rule, "/<category_slug>/<article_slug>")


if __name__ == "__main__":
    unittest.main()
