import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import InternalServerError

from app import create_app
from components.decorators.auth import admin_required, login_required
from components.decorators.db import get_session
from components.forms.category import CategoryForm, coerce_empty_string_to_none
from components.forms.login import CHURCH_RANK_NON_MONK, LoginForm, RegistrationForm
from views.dashboard.home.views import (
    _get_login_attempts,
    _login_attempt_key,
    _register_failed_login,
    _safe_next_url,
)


class FormValidationTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SECRET_KEY="tests", WTF_CSRF_ENABLED=False)
        self.ctx = self.app.test_request_context("/")
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()

    def test_category_parent_coercion_and_required_name(self):
        self.assertIsNone(coerce_empty_string_to_none(""))
        self.assertEqual(coerce_empty_string_to_none("17"), 17)

        form = CategoryForm(formdata=MultiDict({"name": "", "parent_id": ""}))
        form.parent_id.choices = [("", "Нет"), ("1", "Корень")]
        self.assertFalse(form.validate())
        self.assertIn("Поле обязательно для заполнения", form.name.errors)

        form = CategoryForm(
            formdata=MultiDict({"name": "Храмы", "slug": "", "parent_id": ""})
        )
        form.parent_id.choices = [("", "Нет")]
        self.assertTrue(form.validate(), form.errors)
        self.assertIsNone(form.parent_id.data)

    def test_login_form_requires_both_credentials(self):
        form = LoginForm(formdata=MultiDict({"username_or_email": "", "password": ""}))
        self.assertFalse(form.validate())
        self.assertTrue(form.username_or_email.errors)
        self.assertTrue(form.password.errors)

    def test_registration_validates_lengths_email_and_confirmation(self):
        form = RegistrationForm(
            formdata=MultiDict(
                {
                    "username": "abc",
                    "email": "wrong",
                    "password": "short",
                    "confirm_password": "different",
                    "firstname": "Иван",
                    "surname": "Петров",
                    "church_rank": "",
                }
            )
        )
        form.church_rank.choices = CHURCH_RANK_NON_MONK
        self.assertFalse(form.validate())
        self.assertTrue(form.username.errors)
        self.assertTrue(form.email.errors)
        self.assertTrue(form.password.errors)
        self.assertTrue(form.confirm_password.errors)

        valid = RegistrationForm(
            formdata=MultiDict(
                {
                    "username": "ivanpetrov",
                    "email": "ivan@example.com",
                    "password": "long-password",
                    "confirm_password": "long-password",
                    "firstname": "Иван",
                    "surname": "Петров",
                    "church_rank": "priest",
                }
            )
        )
        valid.church_rank.choices = CHURCH_RANK_NON_MONK
        self.assertTrue(valid.validate(), valid.errors)


class AuthHelperTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "tests"
        self.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "login")
        self.app.add_url_rule("/admin", endpoint="admin.dashboard", view_func=lambda: "admin")

    def test_safe_next_accepts_only_local_absolute_paths(self):
        with self.app.test_request_context("/"):
            self.assertEqual(_safe_next_url("/admin/articles?page=2"), "/admin/articles?page=2")
            self.assertEqual(_safe_next_url("https://evil.test/"), "/admin")
            self.assertEqual(_safe_next_url("//evil.test/path"), "/admin")
            self.assertEqual(_safe_next_url("relative"), "/admin")
            self.assertEqual(_safe_next_url(None), "/admin")

    def test_login_attempt_key_is_case_insensitive_and_ip_scoped(self):
        with self.app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            first = _login_attempt_key("Admin")
            second = _login_attempt_key("admin")
            self.assertEqual(first, second)
            self.assertTrue(first.startswith("admin-login-attempts:"))
        with self.app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.2"}):
            self.assertNotEqual(first, _login_attempt_key("admin"))

    def test_login_attempt_cache_failures_degrade_safely(self):
        with patch("views.dashboard.home.views.cache.get", side_effect=RuntimeError("cache")):
            self.assertEqual(_get_login_attempts("key"), 0)

        fake_cache = MagicMock()
        fake_cache.get.return_value = "2"
        with patch("views.dashboard.home.views.cache", fake_cache), patch(
            "views.dashboard.home.views.config.LOGIN_BLOCK_SECONDS", 120
        ):
            _register_failed_login("key")
        fake_cache.set.assert_called_once_with("key", 3, timeout=120)


class AuthDecoratorTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "tests"
        self.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "login")
        self.app.add_url_rule("/admin", endpoint="admin.dashboard", view_func=lambda: "admin")

        @self.app.route("/private")
        @login_required
        def private(current_user=None):
            return f"hello:{current_user.username}"

        @self.app.route("/admin-only")
        @admin_required
        def admin_only(current_user=None):
            return f"admin:{current_user.username}"

        self.client = self.app.test_client()

    def test_login_required_redirects_anonymous_and_preserves_next(self):
        response = self.client.get("/private?tab=1")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login?next=/private?tab%3D1", response.location)

    def test_login_required_clears_stale_session_and_injects_user(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = "7"
        user = SimpleNamespace(id=7, username="alex", role="editor", is_admin=False, can_login=True, has_access=True, session_version=0)
        with patch("components.decorators.auth.db_session.get", return_value=user) as getter:
            response = self.client.get("/private")
        self.assertEqual(response.data, b"hello:alex")
        getter.assert_called_once()

        with self.client.session_transaction() as sess:
            sess["user_id"] = "broken"
        response = self.client.get("/private")
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertNotIn("user_id", sess)

    def test_admin_required_rejects_editor_and_allows_admin(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = "1"
        editor = SimpleNamespace(id=1, username="editor", role="editor", is_admin=False, can_login=True, has_access=True, session_version=0)
        with patch("components.decorators.auth.db_session.get", return_value=editor):
            response = self.client.get("/admin-only")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/admin"))

        admin = SimpleNamespace(id=1, username="root", role="admin", is_admin=True, can_login=True, has_access=True, session_version=0)
        with patch("components.decorators.auth.db_session.get", return_value=admin):
            response = self.client.get("/admin-only")
        self.assertEqual(response.data, b"admin:root")


class DatabaseDecoratorTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "tests"

    def test_session_is_injected_and_closed_after_success(self):
        fake_session = MagicMock()

        class Target:
            @get_session
            def run(self, db_session=None):
                return db_session

        with self.app.test_request_context("/"), patch(
            "components.decorators.db.db_session", fake_session
        ):
            self.assertIs(Target().run(), fake_session)
        fake_session.close.assert_called_once()

    def test_debug_exception_rolls_back_closes_and_reraises(self):
        self.app.debug = True
        fake_session = MagicMock()

        class Target:
            @get_session
            def run(self, db_session=None):
                raise ValueError("boom")

        with self.app.test_request_context("/"), patch(
            "components.decorators.db.db_session", fake_session
        ):
            with self.assertRaises(ValueError):
                Target().run()
        fake_session.rollback.assert_called_once()
        fake_session.close.assert_called_once()

    def test_production_exception_is_converted_to_internal_server_error(self):
        self.app.debug = False
        fake_session = MagicMock()

        class Target:
            @get_session
            def run(self, db_session=None):
                raise ValueError("boom")

        with self.app.test_request_context("/"), patch(
            "components.decorators.db.db_session", fake_session
        ):
            with self.assertRaises(InternalServerError):
                Target().run()
        fake_session.rollback.assert_called_once()
        fake_session.close.assert_called_once()


class AppFactoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.client = cls.app.test_client()

    def test_all_major_route_groups_are_registered(self):
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        expected = {
            "public.home",
            "public.article_detail",
            "public.article_detail_with_category",
            "public.articles_by_category",
            "public.search_suggest",
            "admin.dashboard",
            "admin.articles_list",
            "admin.categories_create",
            "admin.users_list",
            "auth.login",
            "auth.logout",
        }
        self.assertTrue(expected.issubset(endpoints), expected - endpoints)

    def test_security_headers_and_error_page_are_applied(self):
        response = self.client.get(
            "/__definitely_missing__", base_url="https://genealogiya-i-cerkov.ru"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertIn("max-age=31536000", response.headers["Strict-Transport-Security"])

    def test_math_filters_are_registered(self):
        self.assertAlmostEqual(self.app.jinja_env.filters["sin"](30), 0.5, places=6)
        self.assertAlmostEqual(self.app.jinja_env.filters["cos"](60), 0.5, places=6)
        self.assertAlmostEqual(self.app.jinja_env.filters["radians"](180), 3.14159265, places=6)


if __name__ == "__main__":
    unittest.main()
