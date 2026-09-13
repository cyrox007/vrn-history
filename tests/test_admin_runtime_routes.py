import unittest
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import patch

from flask import url_for
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, Category, User
from components.models.user import default_user_data
from database import Base


class AdminRuntimeRouteTests(unittest.TestCase):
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
            username="administrator",
            email="admin@example.test",
            hash_password="unused",
            user_data={**default_user_data(), "firstname": "Админ", "surname": "Тестов", "role": "admin"},
        )
        self.admin.set_password("admin-password")
        self.editor = User(
            username="editoruser",
            email="editor@example.test",
            hash_password="unused",
            user_data={**default_user_data(), "firstname": "Иван", "surname": "Редактор", "role": "editor"},
        )
        self.editor.set_password("editor-password")
        self.category = Category(name="Храмы", slug="churches", description="<p>Описание</p>")
        self.article = Article(
            title="Старая статья",
            content="<p>Исходный текст статьи</p>",
            slug="old-article",
            status="published",
            author=self.admin,
            category=self.category,
            created_at=datetime(2026, 1, 1),
        )
        self.db.add_all([self.admin, self.editor, self.category, self.article])
        self.db.commit()

        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(patch("components.decorators.auth.db_session", self.db))
        self.stack.enter_context(patch("views.dashboard.articles.views.add_article_to_index"))
        self.stack.enter_context(patch("views.dashboard.articles.views.delete_article_from_index"))

        self.client = self.app.test_client()
        self._login_as(self.admin.id)

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/"):
            return url_for(endpoint, **values)

    def _login_as(self, user_id):
        with self.client.session_transaction() as sess:
            sess["user_id"] = str(user_id)

    def _refresh(self):
        self.db.expire_all()

    def test_dashboard_and_major_admin_lists_render_with_sqlite_data(self):
        endpoints = (
            ("admin.dashboard", {}),
            ("admin.articles_list", {}),
            ("admin.users_list", {}),
            ("admin.categories_edit", {"category_id": self.category.id}),
            ("admin.articles_edit", {"article_id": self.article.id}),
            ("admin.user_edit", {"user_id": self.editor.id}),
        )
        for endpoint, values in endpoints:
            with self.subTest(endpoint=endpoint):
                response = self.client.get(self._url(endpoint, **values))
                self.assertEqual(response.status_code, 200, response.data[:500])

    def test_category_create_edit_duplicate_and_delete_guards(self):
        create_url = self._url("admin.categories_create")
        response = self.client.post(
            create_url,
            data={"name": "Новый раздел", "slug": "new-section", "description": "<script>x</script><p>Текст</p>"},
        )
        self.assertEqual(response.status_code, 302)
        created = self.db.query(Category).filter_by(slug="new-section").one()
        self.assertNotIn("script", created.description)

        response = self.client.post(
            self._url("admin.categories_edit", category_id=created.id),
            data={
                "name": "Новый раздел 2",
                "slug": "new-section-2",
                "parent_id": str(self.category.id),
                "description": "<p>Обновлено</p>",
            },
        )
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertEqual(created.name, "Новый раздел 2")
        self.assertEqual(created.parent_id, self.category.id)

        response = self.client.post(
            create_url,
            data={"name": "Дубликат", "slug": "new-section-2"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.query(Category).filter_by(slug="new-section-2").count(), 1)

        blocked = self.client.post(
            self._url("admin.categories_delete", category_id=self.category.id)
        )
        self.assertEqual(blocked.status_code, 302)
        self.assertIsNotNone(self.db.get(Category, self.category.id))

        leaf = Category(name="Пустой", slug="empty-leaf")
        self.db.add(leaf)
        self.db.commit()
        deleted = self.client.post(self._url("admin.categories_delete", category_id=leaf.id))
        self.assertEqual(deleted.status_code, 302)
        self.assertIsNone(self.db.get(Category, leaf.id))

    def test_category_validation_rejects_missing_fields_bad_parent_and_cycle(self):
        create_url = self._url("admin.categories_create")
        self.assertEqual(self.client.post(create_url, data={"name": "", "slug": ""}).status_code, 302)
        self.assertEqual(
            self.client.post(create_url, data={"name": "X", "slug": "x", "parent_id": "bad"}).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(create_url, data={"name": "X", "slug": "x", "parent_id": "999999"}).status_code,
            302,
        )

        child = Category(name="Child", slug="child", parent=self.category)
        self.db.add(child)
        self.db.commit()
        response = self.client.post(
            self._url("admin.categories_edit", category_id=self.category.id),
            data={"name": self.category.name, "slug": self.category.slug, "parent_id": str(child.id)},
        )
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertIsNone(self.category.parent_id)

    def test_article_create_edit_unpublish_and_soft_delete(self):
        response = self.client.post(
            self._url("admin.articles_create"),
            data={
                "title": "Новая статья",
                "content": "<p>Полный текст</p><script>bad()</script>",
                "slug": "new-article",
                "category_id": str(self.category.id),
                "tags": "История, Архив",
                "status": "published",
                "commemoration_date": "1901-09-13",
                "commemoration_type": "clergy_death",
            },
        )
        self.assertEqual(response.status_code, 302, response.data[:500])
        created = self.db.query(Article).filter_by(slug="new-article").one()
        self.assertNotIn("script", created.content)
        self.assertEqual(created.commemoration_date.isoformat(), "1901-09-13")
        self.assertEqual({tag.name for tag in created.tags}, {"История", "Архив"})

        response = self.client.post(
            self._url("admin.articles_edit", article_id=created.id),
            data={
                "title": "Изменённая статья",
                "content": "<p>Изменённый текст</p>",
                "slug": "new-article",
                "category_id": "",
                "tags": "Архив",
                "status": "draft",
                "commemoration_date": "bad-date",
                "commemoration_type": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertEqual(created.title, "Изменённая статья")
        self.assertEqual(created.status, "draft")
        self.assertIsNone(created.category_id)
        self.assertIsNone(created.commemoration_type)
        self.assertEqual([tag.name for tag in created.tags], ["Архив"])

        response = self.client.post(self._url("admin.articles_delete", article_id=created.id))
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertEqual(created.status, "deleted")

    def test_article_validation_and_missing_entities_have_safe_responses(self):
        response = self.client.post(
            self._url("admin.articles_create"),
            data={"title": "Без текста", "content": "<p><br></p>", "slug": "empty", "status": "published"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.db.query(Article).filter_by(slug="empty").first())

        response = self.client.post(
            self._url("admin.articles_create"),
            data={"title": "", "content": "text", "slug": "", "status": "draft"},
        )
        self.assertEqual(response.status_code, 400)

        self.assertEqual(
            self.client.get(self._url("admin.articles_edit", article_id=999999)).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(self._url("admin.articles_delete", article_id=999999)).status_code,
            302,
        )

    def test_user_profile_password_self_delete_guard_and_other_delete(self):
        edit_url = self._url("admin.user_edit", user_id=self.editor.id)
        response = self.client.post(
            edit_url,
            data={
                "firstname": "Пётр",
                "middlename": "Иванович",
                "surname": "Новый",
                "church_rank": "priest",
            },
        )
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertEqual(self.editor.user_data["firstname"], "Пётр")
        self.assertEqual(self.editor.user_data["church_rank"], "priest")

        response = self.client.post(
            self._url("admin.user_change_password", user_id=self.editor.id),
            data={"password": "new-password", "confirm_password": "new-password"},
        )
        self.assertEqual(response.status_code, 302)
        self._refresh()
        self.assertTrue(self.editor.check_password("new-password"))

        own_delete = self.client.post(self._url("admin.user_delete", user_id=self.admin.id))
        self.assertEqual(own_delete.status_code, 302)
        self.assertIsNotNone(self.db.get(User, self.admin.id))

        other_delete = self.client.post(self._url("admin.user_delete", user_id=self.editor.id))
        self.assertEqual(other_delete.status_code, 302)
        self.assertIsNone(self.db.get(User, self.editor.id))

    def test_user_invalid_profile_password_and_missing_user(self):
        response = self.client.post(
            self._url("admin.user_edit", user_id=self.editor.id),
            data={"firstname": "", "surname": ""},
        )
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            self._url("admin.user_change_password", user_id=self.editor.id),
            data={"password": "short", "confirm_password": "different"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.editor.check_password("short"))

        self.assertEqual(self.client.get(self._url("admin.user_edit", user_id=999999)).status_code, 404)
        self.assertEqual(self.client.post(self._url("admin.user_delete", user_id=999999)).status_code, 404)

    def test_login_failure_success_and_logout_round_trip(self):
        with self.client.session_transaction() as sess:
            sess.clear()

        login_url = self._url("auth.login")
        failed = self.client.post(
            login_url,
            data={"username_or_email": "administrator", "password": "wrong"},
        )
        self.assertEqual(failed.status_code, 401)

        success = self.client.post(
            login_url,
            data={"username_or_email": "administrator", "password": "admin-password"},
        )
        self.assertEqual(success.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get("user_id"), str(self.admin.id))

        logout = self.client.post(self._url("auth.logout"))
        self.assertEqual(logout.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertNotIn("user_id", sess)


if __name__ == "__main__":
    unittest.main()
