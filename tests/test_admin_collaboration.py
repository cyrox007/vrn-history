import fnmatch
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from flask import url_for
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, Category, User, UserActivity
from components.models.user import default_user_data
from database import Base
from services.admin_audit import list_activity, record_activity
from setting import config


ROOT = Path(__file__).resolve().parents[1]


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.fail = False
        self.ttls = {}

    def _check(self):
        if self.fail:
            raise ConnectionError("redis unavailable")

    def setex(self, key, ttl, value):
        self._check()
        key = str(key)
        self.values[key] = value.encode("utf-8") if isinstance(value, str) else value
        self.ttls[key] = ttl
        return True

    def get(self, key):
        self._check()
        return self.values.get(str(key))

    def delete(self, *keys):
        self._check()
        removed = 0
        for key in keys:
            key = str(key)
            if key in self.values:
                removed += 1
                self.values.pop(key, None)
                self.ttls.pop(key, None)
        return removed

    def scan_iter(self, match=None, count=None):
        self._check()
        pattern = match or "*"
        for key in list(self.values):
            if fnmatch.fnmatch(key, pattern):
                yield key.encode("utf-8")


class AdminCollaborationRuntimeTests(unittest.TestCase):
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
            username="collab-admin",
            email="collab-admin@example.test",
            hash_password="unused",
            user_data={
                **default_user_data(),
                "firstname": "Александр",
                "surname": "Администратор",
                "role": "admin",
            },
        )
        self.admin.set_password("admin-password")
        self.editor = User(
            username="collab-editor",
            email="collab-editor@example.test",
            hash_password="unused",
            user_data={
                **default_user_data(),
                "firstname": "Иван",
                "surname": "Редактор",
                "role": "editor",
            },
        )
        self.editor.set_password("editor-password")
        self.category = Category(name="Совместная работа", slug="collaboration")
        self.article = Article(
            title="Исходная статья",
            content="<p>Исходный текст</p>",
            slug="collaboration-article",
            status="published",
            author=self.admin,
            category=self.category,
            created_at=datetime(2026, 9, 1, 10, 0, 0),
            updated_at=datetime(2026, 9, 1, 10, 0, 0),
        )
        self.db.add_all([self.admin, self.editor, self.category, self.article])
        self.db.commit()
        self.admin_id = self.admin.id
        self.editor_id = self.editor.id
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
        self._login_as(self.admin_id, self.admin.username)

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/"):
            return url_for(endpoint, **values)

    def _login_as(self, user_id, username=None):
        with self.client.session_transaction() as sess:
            sess.clear()
            sess["user_id"] = user_id
            if username:
                sess["username"] = username

    def _article_version(self):
        self.db.expire_all()
        article = self.db.get(Article, self.article_id)
        return article.updated_at.isoformat()

    def _identity(self):
        return str(self.admin_id)

    def test_existing_article_autosave_roundtrip_sanitizes_and_discards(self):
        autosave = self._url("admin.article_autosave")
        response = self.client.post(
            autosave,
            data={
                "editor_user_id": self._identity(),
                "article_id": str(self.article_id),
                "title": "Рабочая версия",
                "content": "<p>Безопасный текст</p><script>bad()</script>",
                "slug": "collaboration-article",
                "status": "draft",
                "active_tab": "content",
            },
        )
        self.assertEqual(response.status_code, 200, response.data)
        result = response.get_json()
        self.assertTrue(result["saved"])
        self.assertEqual(result["article_updated_at"], "2026-09-01T10:00:00")

        query = {"article_id": self.article_id, "editor_user_id": self._identity()}
        loaded = self.client.get(autosave, query_string=query)
        self.assertEqual(loaded.status_code, 200)
        draft = loaded.get_json()["draft"]
        self.assertEqual(draft["fields"]["title"], ["Рабочая версия"])
        self.assertNotIn("<script", draft["fields"]["content"][0])
        self.assertEqual(draft["base_updated_at"], "2026-09-01T10:00:00")
        self.assertTrue(draft["recoverable"])

        discarded = self.client.delete(autosave, query_string=query)
        self.assertEqual(discarded.status_code, 200)
        self.assertTrue(discarded.get_json()["discarded"])
        self.assertIsNone(self.client.get(autosave, query_string=query).get_json()["draft"])

    def test_new_article_autosave_requires_draft_token(self):
        autosave = self._url("admin.article_autosave")
        missing = self.client.post(
            autosave,
            data={"editor_user_id": self._identity(), "title": "Без токена"},
        )
        self.assertEqual(missing.status_code, 400)

        saved = self.client.post(
            autosave,
            data={
                "editor_user_id": self._identity(),
                "draft_token": "new-article-tab-123456",
                "title": "Новая статья",
                "content": "<p>Черновик</p>",
                "status": "draft",
            },
        )
        self.assertEqual(saved.status_code, 200)
        loaded = self.client.get(
            autosave,
            query_string={
                "editor_user_id": self._identity(),
                "draft_token": "new-article-tab-123456",
            },
        ).get_json()["draft"]
        self.assertEqual(loaded["fields"]["title"], ["Новая статья"])

    def test_autosave_redis_failure_does_not_hide_current_article_version(self):
        self.redis.fail = True
        autosave = self._url("admin.article_autosave")
        failed_save = self.client.post(
            autosave,
            data={
                "editor_user_id": self._identity(),
                "article_id": self.article_id,
                "title": "X",
            },
        )
        self.assertEqual(failed_save.status_code, 503)

        read = self.client.get(
            autosave,
            query_string={
                "editor_user_id": self._identity(),
                "article_id": self.article_id,
            },
        )
        self.assertEqual(read.status_code, 200)
        payload = read.get_json()
        self.assertFalse(payload["autosave_available"])
        self.assertEqual(payload["article_updated_at"], "2026-09-01T10:00:00")

    def test_stale_manual_edit_is_rejected_before_overwrite(self):
        response = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data={
                "editor_user_id": self._identity(),
                "base_updated_at": "2026-08-31T23:59:59",
                "title": "Нельзя перезаписать",
                "content": "<p>Чужая версия</p>",
                "slug": "collaboration-article",
                "status": "published",
            },
        )
        self.assertEqual(response.status_code, 409, response.data)
        self.assertTrue(response.get_json()["conflict"])
        self.db.expire_all()
        self.assertEqual(self.db.get(Article, self.article_id).title, "Исходная статья")

    def test_successful_manual_edit_clears_draft_and_writes_activity(self):
        autosave = self._url("admin.article_autosave")
        self.assertEqual(
            self.client.post(
                autosave,
                data={
                    "editor_user_id": self._identity(),
                    "article_id": self.article_id,
                    "title": "Рабочая версия",
                    "content": "<p>Рабочая версия</p>",
                },
            ).status_code,
            200,
        )
        self.assertTrue(self.redis.values)

        response = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data={
                "editor_user_id": self._identity(),
                "base_updated_at": self._article_version(),
                "title": "Сохранённая версия",
                "content": "<p>Итоговый текст</p>",
                "slug": "collaboration-article",
                "category_id": str(self.category_id),
                "tags": "",
                "status": "published",
                "commemoration_date": "",
                "commemoration_type": "",
            },
        )
        self.assertEqual(response.status_code, 302, response.data[:500])
        self.assertFalse(any("article-draft" in key for key in self.redis.values))
        self.db.expire_all()
        self.assertEqual(self.db.get(Article, self.article_id).title, "Сохранённая версия")
        audit = self.db.query(UserActivity).filter_by(action="article.update").one()
        self.assertEqual(audit.user_id, self.admin_id)
        self.assertEqual(audit.username, "collab-admin")
        self.assertEqual(audit.entity_id, self.article_id)
        self.assertEqual(audit.changes["status"], "published")

    def test_live_state_tracks_tabs_and_article_context(self):
        live = self._url("admin.live_state")
        first = self.client.post(
            live,
            json={
                "editor_user_id": self.admin_id,
                "tab_id": "tab-12345678",
                "path": "/article/1/edit",
                "resource_type": "article",
                "resource_id": self.article_id,
                "resource_title": "Исходная статья",
            },
        )
        self.assertEqual(first.status_code, 200, first.data)
        items = first.get_json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["display_name"], "Александр Администратор")
        self.assertEqual(items[0]["resource_id"], self.article_id)

        overwritten = self.client.post(
            live,
            json={
                "editor_user_id": self.admin_id,
                "tab_id": "tab-12345678",
                "path": "/articles",
                "resource_type": "admin-page",
                "resource_title": "Статьи и разделы",
            },
        )
        self.assertEqual(len(overwritten.get_json()["items"]), 1)
        self.assertEqual(overwritten.get_json()["items"][0]["resource_type"], "admin-page")

        second_tab = self.client.post(
            live,
            json={
                "editor_user_id": self.admin_id,
                "tab_id": "tab-abcdefgh",
                "path": "/article/1/edit",
                "resource_type": "article",
                "resource_id": self.article_id,
                "resource_title": "Исходная статья",
            },
        )
        self.assertEqual(len(second_tab.get_json()["items"]), 2)

        invalid = self.client.post(
            live,
            json={"editor_user_id": self.admin_id, "tab_id": "bad", "path": "/"},
        )
        self.assertEqual(invalid.status_code, 400)

    def test_live_state_redis_failure_is_non_fatal(self):
        self.redis.fail = True
        response = self.client.post(
            self._url("admin.live_state"),
            json={
                "editor_user_id": self.admin_id,
                "tab_id": "tab-12345678",
                "path": "/",
            },
        )
        self.assertEqual(response.status_code, 503)

    def test_activity_journal_is_persistent_filterable_and_admin_only(self):
        self.assertTrue(record_activity(
            user_id=self.admin_id,
            username=self.admin.username,
            action="article.update",
            entity_type="article",
            entity_id=self.article_id,
            description="Тестовое изменение",
            changes={"status": "draft"},
            ip_address="127.0.0.1",
            db_session=self.db,
        ))
        rows, total, pages, page = list_activity(
            self.db,
            action="article.update",
            entity_type="article",
        )
        self.assertEqual(total, 1)
        self.assertEqual(pages, 1)
        self.assertEqual(page, 1)
        self.assertEqual(rows[0].changes, {"status": "draft"})

        page_response = self.client.get(self._url("admin.activity_list"))
        self.assertEqual(page_response.status_code, 200, page_response.data[:500])
        self.assertIn("Тестовое изменение".encode("utf-8"), page_response.data)

        self._login_as(self.editor_id, self.editor.username)
        forbidden = self.client.get(self._url("admin.activity_list"))
        self.assertEqual(forbidden.status_code, 302)

    def test_category_mutation_is_written_to_activity_journal(self):
        response = self.client.post(
            self._url("admin.categories_create"),
            data={"name": "Новый журналируемый раздел", "slug": "audit-category"},
        )
        self.assertEqual(response.status_code, 302)
        self.db.expire_all()
        event = self.db.query(UserActivity).filter_by(action="category.create").one()
        self.assertEqual(event.username, self.admin.username)
        self.assertEqual(event.changes["name"], "Новый журналируемый раздел")


class AdminCollaborationStaticTests(unittest.TestCase):
    def test_editor_and_admin_shell_include_collaboration_assets(self):
        base = (ROOT / "templates/admin/^core/base.html").read_text(encoding="utf-8")
        sidebar = (ROOT / "templates/admin/^shared/sidebar/index.html").read_text(encoding="utf-8")
        autosave = (ROOT / "static/js/article-autosave.js").read_text(encoding="utf-8")
        live = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")

        self.assertIn("admin-live-state-url", base)
        self.assertIn("admin-session-user-id", base)
        self.assertIn("article-autosave.js", base)
        self.assertIn("admin-live-state.js", base)
        self.assertIn("admin.activity_list", sidebar)
        self.assertIn("base_updated_at", autosave)
        self.assertIn("editor_user_id", autosave)
        self.assertIn("15000", autosave)
        self.assertIn("article-draft-recovery", autosave)
        self.assertIn("20000", live)
        self.assertIn("catalog-live-editor", live)
        self.assertIn("article-live-warning", live)

    def test_activity_migration_extends_current_research_head(self):
        migration = (ROOT / "alembic/versions/a6f4c8d9e210_add_user_activity_log.py").read_text(encoding="utf-8")
        self.assertIn('revision = "a6f4c8d9e210"', migration)
        self.assertIn('down_revision = "f4b9c2d7a103"', migration)
        self.assertIn('"user_activity"', migration)


if __name__ == "__main__":
    unittest.main()
