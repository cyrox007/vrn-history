import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from setting import config
from utils.html_sanitizer import sanitize_rich_html


class AdminSecurityRegressionTests(unittest.TestCase):
    def test_rich_html_removes_active_content(self):
        source = (
            '<p onclick="alert(1)">Текст<script>alert(1)</script>'
            '<img src="javascript:alert(1)" onerror="alert(1)"></p>'
        )
        cleaned = sanitize_rich_html(source)

        self.assertIn("Текст", cleaned)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("onerror", cleaned)
        self.assertNotIn("javascript:", cleaned)

    def test_admin_mutations_include_csrf_tokens(self):
        root = Path("templates/admin")
        article_form = (root / "articles" / "form.html").read_text(encoding="utf-8")
        category_form = (root / "categories" / "form.html").read_text(encoding="utf-8")
        reindex = (root / "settings" / "reindex.html").read_text(encoding="utf-8")
        header = (root / "^shared" / "header" / "index.html").read_text(encoding="utf-8")
        login = (root / "auth" / "login.html").read_text(encoding="utf-8")

        self.assertIn('name="csrf_token"', article_form)
        self.assertIn("csrf_token()", category_form)
        self.assertIn("X-CSRFToken", reindex)
        self.assertIn('method="post"', header)
        self.assertIn("csrf_token()", header)
        self.assertIn("form.hidden_tag()", login)

    def test_anonymous_admin_shell_ignores_stale_session_user_id(self):
        env = Environment(loader=FileSystemLoader("templates"), autoescape=True)
        env.globals.update(
            url_for=lambda endpoint, **values: f"/{endpoint}",
            csrf_token=lambda: "test-token",
        )
        context = {
            "session": {"user_id": 123},
            "request": {"endpoint": "auth.login"},
        }

        header = env.get_template(
            "admin/^shared/header/index.html"
        ).render(**context)
        sidebar = env.get_template(
            "admin/^shared/sidebar/index.html"
        ).render(**context)

        self.assertNotIn('class="header-user"', header)
        self.assertNotIn('class="admin-sidebar"', sidebar)

    def test_session_cookie_secure_is_opt_in_for_http_compatibility(self):
        settings = Path("setting.py").read_text(encoding="utf-8")
        default_env = Path("default.env").read_text(encoding="utf-8")

        self.assertIn(
            'SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)',
            settings,
        )
        self.assertIn("SESSION_COOKIE_SECURE=True", default_env)

    def test_csrf_time_limit_is_integer_seconds(self):
        app_source = Path("app.py").read_text(encoding="utf-8")
        default_env = Path("default.env").read_text(encoding="utf-8")

        self.assertIsInstance(config.WTF_CSRF_TIME_LIMIT_SECONDS, int)
        self.assertGreater(config.WTF_CSRF_TIME_LIMIT_SECONDS, 0)
        self.assertIn(
            "WTF_CSRF_TIME_LIMIT=config.WTF_CSRF_TIME_LIMIT_SECONDS",
            app_source,
        )
        self.assertNotIn("WTF_CSRF_TIME_LIMIT=timedelta", app_source)
        self.assertIn("WTF_CSRF_TIME_LIMIT_SECONDS=7200", default_env)

    def test_deletions_are_post_only(self):
        category_router = Path(
            "views/dashboard/categories/router.py"
        ).read_text(encoding="utf-8")
        article_list = Path(
            "templates/admin/articles/list.html"
        ).read_text(encoding="utf-8")

        self.assertIn("methods=['POST']", category_router)
        self.assertIn("method: 'POST'", article_list)
        self.assertNotIn("window.location.href = e.target.dataset.url", article_list)

    def test_public_logo_has_explicit_contrasting_color_on_header(self):
        css = Path(
            "templates/public/^shared/header/style.css"
        ).read_text(encoding="utf-8")
        rule_start = css.index(".header .sitename a {")
        rule = css[rule_start:css.index("}", rule_start)]
        # Approved light header uses a burgundy brand. Retain the original
        # explicit color regression and add a real contrast check (WCAG AA).
        self.assertIn("color: var(--nav-accent)", rule)
        self.assertIn("background: var(--nav-bg)", css)
        import re
        def luminance(name):
            value = re.search(rf"{name}: #(\w{{6}});", css).group(1)
            channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
            return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))
        first, second = sorted((luminance("--nav-accent"), luminance("--nav-bg")))
        self.assertGreaterEqual((second + .05) / (first + .05), 4.5)

    def test_known_secret_placeholders_are_rejected(self):
        settings = Path("setting.py").read_text(encoding="utf-8")
        self.assertIn("fallback-secret-key-for-development", settings)
        self.assertIn(
            "replace-with-a-random-secret-of-at-least-32-characters",
            settings,
        )
        self.assertIn("config.validate()", Path("app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
