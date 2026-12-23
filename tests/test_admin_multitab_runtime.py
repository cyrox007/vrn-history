import fnmatch
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse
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


ROOT = Path(__file__).resolve().parents[1]


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    @staticmethod
    def _key(key):
        return key.decode("utf-8") if isinstance(key, bytes) else str(key)

    def setex(self, key, ttl, value):
        key = self._key(key)
        self.values[key] = value.encode("utf-8") if isinstance(value, str) else value
        self.ttls[key] = ttl
        return True

    def get(self, key):
        return self.values.get(self._key(key))

    def delete(self, *keys):
        removed = 0
        for key in keys:
            key = self._key(key)
            if key in self.values:
                removed += 1
                self.values.pop(key, None)
                self.ttls.pop(key, None)
        return removed

    def scan_iter(self, match=None, count=None):
        pattern = match or "*"
        for key in list(self.values):
            if fnmatch.fnmatch(key, pattern):
                yield key.encode("utf-8")


class AdminMultitabRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()

        self.admin = User(
            username="multitab-admin",
            email="multitab-admin@example.test",
            hash_password="unused",
            user_data={
                **default_user_data(),
                "firstname": "Александр",
                "surname": "Многовкладочный",
                "role": "admin",
            },
        )
        self.admin.set_password("password")
        self.other_admin = User(
            username="second-admin",
            email="second-admin@example.test",
            hash_password="unused",
            user_data={
                **default_user_data(),
                "firstname": "Второй",
                "surname": "Администратор",
                "role": "admin",
            },
        )
        self.other_admin.set_password("second-password")
        self.category = Category(name="Многовкладочность", slug="multitab")
        self.article = Article(
            title="Исходная статья",
            content="<p>Исходный текст</p>",
            slug="multitab-article",
            status="published",
            author=self.admin,
            category=self.category,
            created_at=datetime(2026, 9, 1, 10, 0, 0),
            updated_at=datetime(2026, 9, 1, 10, 0, 0),
        )
        self.db.add_all([self.admin, self.other_admin, self.category, self.article])
        self.db.commit()
        self.admin_id = self.admin.id
        self.other_admin_id = self.other_admin.id
        self.article_id = self.article.id
        self.category_id = self.category.id

        self.redis = FakeRedis()
        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(patch("components.decorators.auth.db_session", self.db))
        self.stack.enter_context(patch.object(config, "redis", self.redis))
        self.stack.enter_context(patch("services.admin_audit.SessionFactory", side_effect=self.Session))
        self.stack.enter_context(patch("views.dashboard.articles.views.add_article_to_index"))
        self.stack.enter_context(patch("views.dashboard.articles.views.delete_article_from_index"))

        self.client = self.app.test_client()
        self._login_session(self.admin_id, self.admin.username)

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/"):
            return url_for(endpoint, **values)

    def _login_session(self, user_id, username):
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["user_id"] = user_id
            sess["username"] = username

    def _version(self):
        self.db.expire_all()
        return self.db.get(Article, self.article_id).updated_at.isoformat()

    def _autosave(self, token, title, base_version=None, user_id=None):
        rendered_user_id = self.admin_id if user_id is None else user_id
        return self.client.post(
            self._url("admin.article_autosave"),
            data={
                "editor_user_id": rendered_user_id,
                "article_id": self.article_id,
                "draft_token": token,
                "base_updated_at": base_version or self._version(),
                "title": title,
                "content": f"<p>{title}</p>",
                "slug": "multitab-article",
                "status": "published",
            },
        )

    def _valid_edit_payload(self, **overrides):
        payload = {
            "editor_user_id": str(self.admin_id),
            "draft_token": "draft-tab-manual12",
            "title": "Сохранённая статья",
            "content": "<p>Сохранённый текст</p>",
            "slug": "multitab-article",
            "category_id": str(self.category_id),
            "tags": "",
            "status": "published",
            "commemoration_date": "",
            "commemoration_type": "",
        }
        payload.update(overrides)
        return payload

    def _draft_query(self, token):
        return {
            "editor_user_id": self.admin_id,
            "article_id": self.article_id,
            "draft_token": token,
        }

    def _live_payload(self, tab_id, article_id=None, rendered_user_id=None):
        article_id = self.article_id if article_id is None else article_id
        return {
            "editor_user_id": self.admin_id if rendered_user_id is None else rendered_user_id,
            "tab_id": tab_id,
            "path": f"/article/{article_id}/edit",
            "resource_type": "article",
            "resource_id": article_id,
            "resource_title": f"Статья {article_id}",
            "visibility_state": "visible",
        }

    def test_two_tabs_of_same_article_keep_independent_drafts(self):
        base = self._version()
        token_a = "draft-tab-aaaaaaaa"
        token_b = "draft-tab-bbbbbbbb"
        self.assertEqual(self._autosave(token_a, "Версия A", base).status_code, 200)
        self.assertEqual(self._autosave(token_b, "Версия B", base).status_code, 200)

        autosave = self._url("admin.article_autosave")
        draft_a = self.client.get(autosave, query_string=self._draft_query(token_a)).get_json()["draft"]
        draft_b = self.client.get(autosave, query_string=self._draft_query(token_b)).get_json()["draft"]

        self.assertEqual(draft_a["fields"]["title"], ["Версия A"])
        self.assertEqual(draft_b["fields"]["title"], ["Версия B"])
        self.assertEqual(draft_a["base_updated_at"], base)
        self.assertEqual(draft_b["base_updated_at"], base)
        self.assertEqual(len([key for key in self.redis.values if "article-draft" in key]), 2)

    def test_first_autosave_after_other_tab_save_does_not_rebase_stale_form(self):
        stale_base = self._version()
        article = self.db.get(Article, self.article_id)
        article.updated_at = datetime(2026, 9, 2, 12, 0, 0)
        self.db.commit()
        current_version = self._version()
        self.assertNotEqual(stale_base, current_version)

        token = "draft-tab-stale123"
        response = self._autosave(token, "Старая форма", stale_base)
        self.assertEqual(response.status_code, 200, response.data)

        payload = self.client.get(
            self._url("admin.article_autosave"),
            query_string=self._draft_query(token),
        ).get_json()
        self.assertEqual(payload["article_updated_at"], current_version)
        self.assertEqual(payload["draft"]["base_updated_at"], stale_base)
        self.assertTrue(payload["draft"]["recoverable"])
        self.assertTrue(payload["draft"]["stale"])

    def test_successful_save_removes_only_current_tab_draft(self):
        base = self._version()
        token_a = "draft-tab-saveaaaa"
        token_b = "draft-tab-keepbbbb"
        self.assertEqual(self._autosave(token_a, "Сохранить A", base).status_code, 200)
        self.assertEqual(self._autosave(token_b, "Оставить B", base).status_code, 200)

        response = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data=self._valid_edit_payload(draft_token=token_a, base_updated_at=base),
        )
        self.assertEqual(response.status_code, 302, response.data[:500])

        keys = [key for key in self.redis.values if "article-draft" in key]
        self.assertFalse(any(token_a in key for key in keys))
        self.assertTrue(any(token_b in key for key in keys))
        self.assertNotEqual(self._version(), base)

        remaining = self.client.get(
            self._url("admin.article_autosave"),
            query_string=self._draft_query(token_b),
        ).get_json()["draft"]
        self.assertEqual(remaining["base_updated_at"], base)

    def test_editor_get_is_bound_to_exact_rendered_version_and_user(self):
        edit_url = self._url("admin.articles_edit", article_id=self.article_id)
        first = self.client.get(edit_url)
        self.assertEqual(first.status_code, 302)
        location = first.headers["Location"]
        query = parse_qs(urlparse(location).query)
        self.assertEqual(query["edit_version"], [self._version()])
        self.assertEqual(query["editor_user_id"], [str(self.admin_id)])

        rendered = self.client.get(location)
        self.assertEqual(rendered.status_code, 200, rendered.data[:500])

        old_location = location
        article = self.db.get(Article, self.article_id)
        article.updated_at = datetime(2026, 9, 3, 9, 30, 0)
        self.db.commit()
        current_version = self._version()

        refreshed = self.client.get(old_location)
        self.assertEqual(refreshed.status_code, 302)
        refreshed_query = parse_qs(urlparse(refreshed.headers["Location"]).query)
        self.assertEqual(refreshed_query["edit_version"], [current_version])
        self.assertEqual(refreshed_query["editor_user_id"], [str(self.admin_id)])

    def test_create_editor_get_is_bound_to_rendered_user_for_no_js_submit(self):
        create_url = self._url("admin.articles_create")
        first = self.client.get(create_url)
        self.assertEqual(first.status_code, 302)
        query = parse_qs(urlparse(first.headers["Location"]).query)
        self.assertEqual(query["editor_user_id"], [str(self.admin_id)])
        self.assertEqual(self.client.get(first.headers["Location"]).status_code, 200)

    def test_query_version_protects_manual_submit_without_javascript(self):
        edit_url = self._url("admin.articles_edit", article_id=self.article_id)
        version = self._version()

        missing = self.client.post(edit_url, data=self._valid_edit_payload(base_updated_at=""))
        self.assertEqual(missing.status_code, 409)
        self.assertTrue(missing.get_json()["conflict"])

        stale_url = f"{edit_url}?edit_version={version}&editor_user_id={self.admin_id}"
        article = self.db.get(Article, self.article_id)
        article.updated_at = datetime(2026, 9, 4, 11, 0, 0)
        self.db.commit()

        stale = self.client.post(stale_url, data=self._valid_edit_payload(base_updated_at=""))
        self.assertEqual(stale.status_code, 409)
        self.assertTrue(stale.get_json()["conflict"])

        current_url = f"{edit_url}?edit_version={self._version()}&editor_user_id={self.admin_id}"
        current = self.client.post(current_url, data=self._valid_edit_payload(base_updated_at=""))
        self.assertEqual(current.status_code, 302, current.data[:500])

    def test_live_state_delete_removes_only_closing_page(self):
        live = self._url("admin.live_state")
        second = Article(title="Вторая статья", slug="multitab-second", content="<p>Материал</p>",
                         status="draft", author_id=self.admin_id, category_id=self.category_id)
        self.db.add(second)
        self.db.commit()
        for page_id, article_id in (("page-aaaaaaaa", self.article_id), ("page-bbbbbbbb", second.id)):
            response = self.client.post(live, json=self._live_payload(page_id, article_id))
            self.assertEqual(response.status_code, 200, response.data)

        closed = self.client.delete(
            live,
            json={"editor_user_id": self.admin_id, "tab_id": "page-aaaaaaaa"},
        )
        self.assertEqual(closed.status_code, 200, closed.data)
        items = self.client.get(live).get_json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tab_id"], "page-bbbbbbbb")

    def test_old_tab_cannot_write_after_account_switch(self):
        base = self._version()
        self._login_session(self.other_admin_id, self.other_admin.username)

        autosave = self._autosave("draft-tab-olduser1", "Не должно сохраниться", base, user_id=self.admin_id)
        self.assertEqual(autosave.status_code, 409)
        self.assertTrue(autosave.get_json()["session_changed"])
        self.assertFalse(any("article-draft" in key for key in self.redis.values))

        edit = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data=self._valid_edit_payload(base_updated_at=base),
        )
        self.assertEqual(edit.status_code, 409)
        self.assertTrue(edit.get_json()["session_changed"])
        self.assertEqual(self.db.get(Article, self.article_id).title, "Исходная статья")

        live = self.client.post(
            self._url("admin.live_state"),
            json=self._live_payload("page-olduser12", rendered_user_id=self.admin_id),
        )
        self.assertEqual(live.status_code, 409)
        self.assertTrue(live.get_json()["session_changed"])
        self.assertFalse(any("admin-live" in key for key in self.redis.values))

    def test_logout_clears_presence_but_keeps_recoverable_draft(self):
        base = self._version()
        token = "draft-tab-logout12"
        self.assertEqual(self._autosave(token, "Черновик до выхода", base).status_code, 200)
        self.assertEqual(
            self.client.post(
                self._url("admin.live_state"),
                json=self._live_payload("page-logout123"),
            ).status_code,
            200,
        )
        self.assertTrue(any("article-draft" in key for key in self.redis.values))
        self.assertTrue(any("admin-live" in key for key in self.redis.values))

        logout = self.client.post(self._url("auth.logout"))
        self.assertEqual(logout.status_code, 302)
        self.assertTrue(any("article-draft" in key for key in self.redis.values))
        self.assertFalse(any("admin-live" in key for key in self.redis.values))

    def test_login_as_another_account_clears_previous_presence(self):
        live = self._url("admin.live_state")
        self.assertEqual(
            self.client.post(live, json=self._live_payload("page-switch123")).status_code,
            200,
        )
        self.assertTrue(any("admin-live" in key for key in self.redis.values))

        login = self.client.post(
            self._url("auth.login"),
            data={
                "username_or_email": self.other_admin.username,
                "password": "second-password",
            },
        )
        self.assertEqual(login.status_code, 302, login.data[:500])
        self.assertFalse(any("admin-live" in key for key in self.redis.values))
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get("user_id"), self.other_admin_id)

    def test_short_or_malformed_draft_token_is_rejected(self):
        autosave = self._url("admin.article_autosave")
        short = self.client.post(
            autosave,
            data={
                "editor_user_id": self.admin_id,
                "article_id": self.article_id,
                "draft_token": "short",
                "title": "X",
            },
        )
        self.assertEqual(short.status_code, 400)

        malformed = self.client.post(
            autosave,
            data={
                "editor_user_id": self.admin_id,
                "article_id": self.article_id,
                "draft_token": "bad@@@token",
                "title": "X",
            },
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertFalse(any("bad" in key for key in self.redis.values))


class AdminMultitabStaticTests(unittest.TestCase):
    def test_concurrent_manual_save_takes_database_row_lock(self):
        source = (ROOT / "views/dashboard/articles/autosave_v2.py").read_text(encoding="utf-8")
        self.assertIn(".with_for_update()", source)
        self.assertIn("article.updated_at = datetime.utcnow()", source)
        self.assertIn('request.args.get("edit_version")', source)
        self.assertIn('request.args.get("editor_user_id")', source)

    def test_client_preserves_rendered_version_and_flushes_pending_autosave(self):
        source = (ROOT / "static/js/article-autosave.js").read_text(encoding="utf-8")
        self.assertIn("get('edit_version')", source)
        self.assertIn("let initialVersion = renderedVersion || null", source)
        self.assertIn("if (!initialVersion) setBaseVersion(data.article_updated_at || null)", source)
        self.assertIn("data.set('base_updated_at', initialVersion)", source)
        self.assertIn("data.set('editor_user_id', expectedUserId)", source)
        self.assertIn("await flushDraft()", source)
        self.assertIn("changeRevision === revisionAtStart", source)
        self.assertIn("beforeunload", source)

    def test_live_client_stops_when_shared_session_switches_account(self):
        source = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")
        self.assertIn("editor_user_id: expectedUserId", source)
        self.assertIn("function isSessionFailure(response)", source)
        self.assertIn("[400, 401, 403, 409].includes(response.status)", source)
        self.assertIn("renderSessionChanged()", source)
        self.assertIn("if (sessionChanged) return", source)


if __name__ == "__main__":
    unittest.main()
