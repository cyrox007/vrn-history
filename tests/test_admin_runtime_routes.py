import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import patch

from flask import url_for
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, Category, User, ResearchSuggestion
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
            role="admin", user_data={**default_user_data(), "firstname": "Админ", "surname": "Тестов"},
        )
        self.admin.set_password("admin-password")
        self.editor = User(
            username="editoruser",
            email="editor@example.test",
            hash_password="unused",
            role="editor", user_data={**default_user_data(), "firstname": "Иван", "surname": "Редактор"},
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

        self.admin_id = self.admin.id
        self.editor_id = self.editor.id
        self.category_id = self.category.id
        self.article_id = self.article.id

        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(patch("components.decorators.auth.db_session", self.db))
        self.stack.enter_context(patch("views.dashboard.articles.views.add_article_to_index"))
        self.stack.enter_context(patch("views.dashboard.articles.views.delete_article_from_index"))

        self.client = self.app.test_client()
        self._login_as(self.admin_id)

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/"):
            return url_for(endpoint, **values)

    def _editor_url(self, endpoint, **values):
        url = self._url(endpoint, **values)
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}editor_user_id={self.admin_id}"

    def _login_as(self, user_id):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id

    def _fresh(self, model, object_id):
        self.db.expire_all()
        return self.db.get(model, object_id)

    def test_citation_template_preview_publish_export_and_restore(self):
        from io import BytesIO
        from zipfile import ZipFile

        from bs4 import BeautifulSoup
        from components.models import CitationTemplateVersion

        settings = self._url("admin.citation_settings")
        self.category.slug = "citation-churches"
        self.db.commit()
        article = self._url("public.article_detail_with_category",
                            category_slug=self.category.slug, article_slug="old-article")
        export = self._url("public.article_export", article_slug="old-article", kind="docx")

        def citation():
            response = self.client.get(article)
            self.assertEqual(response.status_code, 200)
            return BeautifulSoup(response.data, "html.parser").select_one("#article-citation-text").get_text()

        self._login_as(self.editor_id)
        for response in (self.client.get(settings), self.client.post(settings, data={"action": "publish"})):
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, self._url("admin.dashboard"))
        self._login_as(self.admin_id)
        original = citation()
        self.assertEqual(self.client.get(settings).status_code, 200)
        fields = {"base_version": "0", "name": "Проверка",
                  "pattern": "{title}[[ — {category}]][[ {publication_year}]] — {url}"}
        preview = self.client.post(settings, data={**fields, "action": "preview"})
        self.assertEqual(preview.status_code, 200)
        self.assertIn("Старая статья — Храмы 2026".encode(), preview.data)
        live = self.client.post(settings, data={**fields, "action": "preview"},
                                headers={"Accept": "application/json"})
        self.assertEqual(live.status_code, 200)
        self.assertIn("Старая статья — Храмы 2026", live.json["previews"][0])
        self.assertTrue(live.json["previews"][1].startswith("Статья без автора и даты — http"))
        self.assertEqual(self.db.query(CitationTemplateVersion).count(), 0)
        self.assertEqual(citation(), original)
        invalid = self.client.post(settings, data={**fields, "action": "publish", "pattern": "{unknown}"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.client.post(settings, data={**fields, "action": "publish"}).status_code, 302)
        current = citation()
        self.assertIn("Старая статья — Храмы 2026", current)
        self.assertEqual(self.client.post(settings, data={**fields, "action": "publish"}).status_code, 400)

        response = self.client.get(export)
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(response.data)) as docx:
            self.assertIn(current.encode(), docx.read("word/document.xml"))

        with patch("views.public.scientific_export.render_pdf", return_value=b"%PDF") as render:
            self.assertEqual(self.client.get(export.removesuffix("docx") + "pdf").status_code, 200)
            self.assertEqual(render.call_args.args[0].article_reference, current)

        version = self.db.query(CitationTemplateVersion).one()
        response = self.client.post(settings, data={
            "action": "restore", "base_version": str(version.id), "restored_from": "0",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(citation(), original)
        versions = self.db.query(CitationTemplateVersion).order_by(CitationTemplateVersion.id).all()
        self.assertEqual(len(versions), 2)
        self.assertIsNone(versions[-1].pattern)
        self.assertEqual(versions[-1].restored_from, 0)
        response = self.client.post(settings, data={
            "action": "restore", "base_version": str(versions[-1].id), "restored_from": str(version.id),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(citation(), current)

    def test_citation_template_version_without_manual_name(self):
        from bs4 import BeautifulSoup
        from components.models import CitationTemplateVersion
        from services.citation_templates import NEW_VERSION_NAME

        settings = self._url("admin.citation_settings")
        response = self.client.get(settings)
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.data, "html.parser")
        self.assertIsNone(soup.select_one('#citation-editor input[name="name"]'))
        self.assertEqual(len(soup.select("#citation-editor [data-citation-preview]")), 1)
        self.assertNotIn("Без автора и даты публикации", soup.get_text(" ", strip=True))

        original_pattern = "{title} — {url}"
        original = {"base_version": "0", "name": "Прежнее название",
                    "pattern": original_pattern, "action": "publish"}
        self.assertEqual(self.client.post(settings, data=original).status_code, 302)
        prior = self.db.query(CitationTemplateVersion).one()
        prior_id = prior.id
        self.assertEqual(prior.name, original["name"])

        fields = {"base_version": str(prior_id), "pattern": "{title} // {url}"}
        preview = self.client.post(settings, data={**fields, "action": "preview"},
                                   headers={"Accept": "application/json"})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.db.query(CitationTemplateVersion).count(), 1)
        self.assertEqual(self.client.post(settings, data={**fields, "action": "publish",
                                                         "pattern": "{title}"}).status_code, 400)
        self.assertEqual(self.client.post(settings, data={**fields, "action": "publish",
                                                         "name": "а" * 121}).status_code, 400)
        self.assertEqual(self.client.post(settings, data={**fields, "action": "publish"}).status_code, 302)
        versions = self.db.query(CitationTemplateVersion).order_by(CitationTemplateVersion.id).all()
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0].name, original["name"])
        current = versions[-1]
        self.assertEqual(current.name, NEW_VERSION_NAME)
        self.assertEqual(current.pattern, fields["pattern"])
        self.assertEqual(self.client.post(settings, data={"action": "restore", "base_version": str(current.id),
                                                         "restored_from": str(prior_id)}).status_code, 302)
        versions = self.db.query(CitationTemplateVersion).order_by(CitationTemplateVersion.id).all()
        self.assertEqual(len(versions), 3)
        self.assertEqual([version.name for version in versions], [original["name"], NEW_VERSION_NAME, original["name"]])
        self.assertEqual(versions[-1].pattern, original_pattern)
        self.assertEqual(versions[-1].restored_from, prior_id)

    def test_dashboard_and_major_admin_lists_render_with_sqlite_data(self):
        endpoints = (
            ("admin.dashboard", {}),
            ("admin.articles_list", {}),
            ("admin.users_list", {}),
            ("admin.categories_edit", {"category_id": self.category_id}),
            ("admin.articles_edit", {"article_id": self.article_id}),
            ("admin.user_edit", {"user_id": self.editor_id}),
        )
        for endpoint, values in endpoints:
            with self.subTest(endpoint=endpoint):
                response = self.client.get(
                    self._url(endpoint, **values),
                    follow_redirects=(endpoint == "admin.articles_edit"),
                )
                self.assertEqual(response.status_code, 200, response.data[:500])

    def test_unknown_role_cannot_use_any_admin_endpoint_and_session_is_cleared(self):
        from sqlalchemy import event
        editor = self.db.get(User, self.editor_id)
        editor.role = None
        editor.user_data = {"firstname": "Старый профиль", "role": "admin"}
        self.db.commit()
        statements = []
        def capture(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(self.engine, "before_cursor_execute", capture)
        try:
            with patch("components.decorators.auth._clear_stale_presence") as clear:
                for rule in self.app.url_map.iter_rules():
                    if not rule.endpoint.startswith("admin."):
                        continue
                    path = self._url(rule.endpoint, **{key: self.article_id for key in rule.arguments})
                    for method in set(rule.methods) & {"GET", "POST", "PUT", "DELETE", "PATCH"}:
                        with self.subTest(endpoint=rule.endpoint, method=method):
                            self._login_as(self.editor_id)
                            response = self.client.open(path, method=method)
                            self.assertEqual(response.status_code, 302)
                            self.assertIn(self._url("auth.login"), response.location)
                            with self.client.session_transaction() as sess:
                                self.assertNotIn("user_id", sess)
                self.assertGreater(clear.call_count, 20)
            self.assertFalse(any(statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                                 for statement in statements))
            self.assertFalse(any("FROM ARTICLES" in statement.upper() for statement in statements))
        finally:
            event.remove(self.engine, "before_cursor_execute", capture)

    def test_correct_password_does_not_authorize_unassigned_role(self):
        login = self._url("auth.login")
        for data in ({"firstname": "Старый"}, {"role": "unknown"}, {"role": []}, {"role": "admin"}):
            with self.subTest(data=data):
                user = self.db.get(User, self.editor_id)
                user.role = None
                user.user_data = data
                self.db.commit()
                client = self.app.test_client()
                with patch("views.dashboard.home.views._get_login_attempts", return_value=0):
                    result = client.post(login, data={"username_or_email": "editoruser", "password": "editor-password"})
                self.assertEqual(result.status_code, 401)
                with client.session_transaction() as sess:
                    self.assertNotIn("user_id", sess)
        user = self.db.get(User, self.editor_id)
        user.role = "editor"
        user.user_data = {"role": "admin"}
        self.db.commit()
        client = self.app.test_client()
        with patch("views.dashboard.home.views._get_login_attempts", return_value=0):
            result = client.post(login, data={"username_or_email": "editoruser", "password": "editor-password"})
        self.assertEqual(result.status_code, 302)
        with client.session_transaction() as sess:
            self.assertEqual(sess["user_id"], self.editor_id)
        # После законного входа удаляем роль: прежняя cookie больше не даёт прав.
        user = self.db.get(User, self.editor_id)
        user.role = None
        user.user_data = {"role": "admin"}
        self.db.commit()
        self.assertIn(login, client.get(self._url("admin.dashboard")).location)
        self.assertEqual(client.get(self._url("admin.dashboard")).status_code, 302)

    def test_registration_respects_existing_switch_and_ignores_forged_role(self):
        from setting import config
        client = self.app.test_client()
        path = self._url("auth.register")
        fields = {"username": "new-role-user", "email": "new-role@example.com",
                  "password": "new-password", "confirm_password": "new-password",
                  "firstname": "Новый", "surname": "Редактор", "church_rank": "", "role": "admin"}
        with patch.object(config, "REGISTRATION_ENABLED", False):
            self.assertEqual(client.post(path, data=fields).status_code, 302)
            self.assertIsNone(User.get_by_username_or_email(self.db, fields["username"]))
        with patch.object(config, "REGISTRATION_ENABLED", True):
            self.assertEqual(client.post(path, data=fields).status_code, 302)
        self.db.expire_all()
        user = User.get_by_username_or_email(self.db, fields["username"])
        self.assertIsNotNone(user)
        self.assertEqual(user.role, "researcher")
        self.assertFalse(user.is_admin)
        self.assertFalse(user.can_access_admin)

    def test_admin_can_inspect_unassigned_roles_without_granting_rights(self):
        user = self.db.get(User, self.editor_id)
        user.role = None
        user.user_data = {"firstname": "Старый", "surname": "Автор"}
        self.db.commit()
        self.assertIn("Нет доступа: роль не назначена".encode(),
                      self.client.get(self._url("admin.users_list")).data)
        path = self._url("admin.user_edit", user_id=self.editor_id)
        self.assertIn("Нет доступа: роль не назначена".encode(), self.client.get(path).data)
        response = self.client.post(path, data={"firstname": "Новый", "surname": "Автор",
                                                "church_rank": "", "role": "admin"})
        self.assertEqual(response.status_code, 302)
        self.db.expire_all()
        current = self.db.get(User, self.editor_id)
        self.assertEqual(current.user_data["firstname"], "Новый")
        self.assertNotIn("role", current.user_data)
        self.assertIsNone(current.role)

    def test_admin_create_edit_search_and_validation(self):
        create = self._url("admin.user_create")
        fields = {"username": "u02-new-user", "email": "u02-new@example.com", "role": "editor",
                  "password": "secure-u02-password", "confirm_password": "secure-u02-password",
                  "firstname": "Новый", "surname": "Автор", "church_rank": ""}
        self.assertEqual(self.client.get(create).status_code, 200)
        for change in ({"role": "guest"}, {"username": "x"}, {"email": "invalid"},
                       {"password": "short", "confirm_password": "short"}, {"username": self.admin.username}):
            response = self.client.post(create, data={**fields, **change})
            self.assertIn(response.status_code, (400, 409), response.data[:300])
        self.assertIsNone(User.get_by_username_or_email(self.db, fields["username"]))
        response = self.client.post(create, data=fields)
        self.assertEqual(response.status_code, 302)
        self.db.expire_all()
        created = User.get_by_username_or_email(self.db, fields["username"])
        self.assertEqual(created.role, "editor")
        self.assertTrue(created.must_change_password)
        self.assertEqual(created.user_data["firstname"], "Новый")
        self.assertNotEqual(created.hash_password, fields["password"])
        self.assertTrue(created.check_password(fields["password"]))
        user_id, old_hash = created.id, created.hash_password
        self.assertIn(self._url("admin.user_edit", user_id=user_id), response.location)
        self.assertIn(self.client.post(create, data=fields).status_code, (400, 409))
        account = self._url("admin.user_account", user_id=user_id)
        fields_edit = {"account-username": "u02-renamed", "account-email": "u02-renamed@example.com",
                       "account-role": "admin"}
        self.assertEqual(self.client.post(account, data={**fields_edit, "account-username": self.admin.username}).status_code, 302)
        self.assertEqual(self._fresh(User, user_id).username, "u02-new-user")
        response = self.client.post(account, data=fields_edit)
        self.assertEqual(response.status_code, 302)
        user = self._fresh(User, user_id)
        self.assertEqual((user.username, user.email, user.role, user.hash_password),
                         ("u02-renamed", "u02-renamed@example.com", "admin", old_hash))
        self.assertEqual(user.user_data["surname"], "Автор")
        path = self._url("admin.users_list")
        result = self.client.get(path, query_string={"q": "u02-renamed", "role": "admin"})
        from bs4 import BeautifulSoup
        self.assertEqual(result.status_code, 200)
        page = BeautifulSoup(result.data, "html.parser")
        self.assertEqual([row.get_text(strip=True) for row in
                          page.select(".user-list__table tbody .admin-table__primary")], ["u02-renamed"])
        denied = self.client.get(path, query_string={"q": "u02-renamed", "role": "editor"})
        self.assertEqual(denied.status_code, 200)
        page = BeautifulSoup(denied.data, "html.parser")
        self.assertEqual(page.select('input[name="q"]')[0]["value"], "u02-renamed")
        self.assertEqual(page.select(".user-list__table tbody tr"), [])
        self.assertIsNotNone(page.select_one(".admin-empty"))

    def test_admin_identity_check_uses_both_columns_and_excludes_edited_user(self):
        from components.models import UserActivity

        create = self._url("admin.user_identity_check")
        edit = self._url("admin.user_identity_check_edit", user_id=self.editor_id)
        self.admin.username = "shared@example.com"
        self.admin.email = "admin@example.com"
        self.editor.email = "editor@example.com"
        self.db.commit()
        before = self.db.query(UserActivity).count()

        def check(path, field, value, state, status=200):
            response = self.client.post(path, json={"field": field, "value": value})
            self.assertEqual(response.status_code, status, response.get_json())
            self.assertEqual(response.json["state"], state)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            if status == 200:
                self.assertEqual(response.json, {"state": state})
            return response

        check(create, "username", "fresh-user", "available")
        check(create, "username", "admin@example.com", "occupied")
        check(create, "email", "shared@example.com", "occupied")
        check(create, "email", "fresh@example.com", "available")
        check(edit, "username", "editoruser", "available")
        check(edit, "email", "editor@example.com", "available")
        check(edit, "email", "shared@example.com", "occupied")
        check(create, "username", "   a   ", "invalid", 422)
        check(create, "email", "bad-email", "invalid", 422)
        check(self._url("admin.user_identity_check_edit", user_id=999999), "username",
              "fresh-user", "unavailable", 404)
        self.assertEqual(self.client.post(create, json={"field": "other", "value": "x"}).status_code, 400)
        self.assertEqual(self.client.post(create, json={"field": "username", "value": []}).status_code, 400)
        self.assertEqual(self.client.post(create, json={"field": "username", "value": "x" * 256}).status_code, 400)
        # Только подсказки: нет записей аудита, изменений аккаунтов и резервирования логина.
        self.assertEqual(self.db.query(UserActivity).count(), before)
        self.assertEqual(self.db.query(User).count(), 2)
        fields = {"username": "fresh-user", "email": "fresh@example.com", "role": "editor",
                  "password": "Temporary-fixture", "confirm_password": "Temporary-fixture",
                  "firstname": "Имя", "surname": "Фамилия", "church_rank": ""}
        self.assertEqual(self.client.post(self._url("admin.user_create"), data=fields).status_code, 302)
        check(create, "username", "fresh-user", "occupied")
        self.assertIn(self.client.post(self._url("admin.user_create"), data=fields).status_code, (400, 409))

    def test_identity_check_admin_and_csrf_required_and_quota_shared(self):
        from bs4 import BeautifulSoup
        from time import time
        from uuid import uuid4

        create = self._url("admin.user_identity_check")
        edit = self._url("admin.user_identity_check_edit", user_id=self.editor_id)
        data = {"field": "username", "value": "fresh-user"}
        self._login_as(self.editor_id)
        with patch("views.dashboard.users.views.User.identity_available") as availability:
            self.assertEqual(self.client.post(create, json=data).status_code, 302)
            self.assertEqual(self.client.post(edit, json=data).status_code, 302)
            availability.assert_not_called()
        with self.client.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.client.post(create, json=data).status_code, 302)
        self._login_as(self.admin_id)
        old_csrf = self.app.config["WTF_CSRF_ENABLED"]
        self.app.config["WTF_CSRF_ENABLED"] = True
        try:
            page = BeautifulSoup(self.client.get(self._url("admin.user_create")).data, "html.parser")
            token = page.select_one('meta[name="csrf-token"]')["content"]
            self.assertEqual(self.client.post(create, json=data).status_code, 400)
            headers = {"X-CSRFToken": token}
            random_bucket = int(time()) + uuid4().int % 10**8
            with patch("views.dashboard.users.views.time", return_value=random_bucket), patch(
                "views.dashboard.users.views._IDENTITY_CHECK_LIMIT", 2
            ):
                self.assertEqual(self.client.post(create, json=data, headers=headers).status_code, 200)
                self.assertEqual(self.client.post(edit, json=data, headers=headers).status_code, 200)
                with patch("views.dashboard.users.views.User.identity_available") as available:
                    exhausted = self.client.post(create, json=data, headers=headers)
                    self.assertEqual(exhausted.status_code, 429)
                    self.assertEqual(exhausted.headers["Retry-After"], "60")
                    available.assert_not_called()
            with patch("views.dashboard.users.views._identity_check_quota", side_effect=RuntimeError):
                self.assertEqual(self.client.post(create, json=data, headers=headers).status_code, 503)
        finally:
            self.app.config["WTF_CSRF_ENABLED"] = old_csrf

    def test_user_form_sections_required_fields_and_monk_without_javascript(self):
        from bs4 import BeautifulSoup
        create = self._url("admin.user_create")
        page = BeautifulSoup(self.client.get(create).data, "html.parser")
        self.assertEqual([x.get_text(strip=True) for x in page.select("fieldset.user-edit__section legend")],
                         ["Учётные данные", "Фамилия, имя, отчество", "Церковный сан и монашество"])
        self.assertEqual({field["name"] for field in page.select("form.user-edit__form [required]")},
                         {"username", "email", "password", "confirm_password", "role", "firstname", "surname"})
        self.assertEqual(len(page.select("select[name=church_rank] optgroup")), 2)
        self.assertIsNotNone(page.select_one('button[data-password-generate][type=button]'))
        self.assertIsNotNone(page.select_one('button[data-password-show][aria-pressed=false]'))
        fields = {"username": "monk-synthetic", "email": "monk@example.com", "role": "editor",
                  "password": "SecretFixtureNeverEcho", "confirm_password": "SecretFixtureNeverEcho",
                  "firstname": "Имя", "surname": "Фамилия", "is_monk": "y", "church_rank": "priest"}
        invalid = self.client.post(create, data=fields)
        self.assertEqual(invalid.status_code, 400)
        self.assertNotIn(fields["password"].encode(), invalid.data)
        self.assertEqual(self.client.post(create, data={**fields, "church_rank": "hieromonk"}).status_code, 302)
        user = User.get_by_username_or_email(self.db, fields["username"])
        self.assertTrue(user.user_data["is_monk"])
        self.assertEqual(user.user_data["church_rank"], "hieromonk")
        edit = self._url("admin.user_edit", user_id=user.id)
        page = BeautifulSoup(self.client.get(edit).data, "html.parser")
        self.assertEqual(page.select_one("select[name=church_rank] option[selected]")["value"], "hieromonk")
        self.assertTrue(page.select_one('input[name=is_monk]').has_attr("checked"))
        self.assertEqual(self.client.post(edit, data={"firstname": "Имя", "surname": "Фамилия",
                                                     "church_rank": "priest"}).status_code, 302)
        user = self._fresh(User, user.id)
        self.assertFalse(user.user_data["is_monk"])
        self.assertEqual(user.user_data["church_rank"], "priest")

    def test_admin_creation_rolls_back_if_profile_write_fails(self):
        from sqlalchemy.exc import SQLAlchemyError
        fields = {"username":"atomic-u02","email":"atomic-u02@example.com","role":"editor",
                  "password":"secure-password","confirm_password":"secure-password",
                  "firstname":"Имя","surname":"Автор","church_rank":""}
        with patch.object(User, "update_profile", side_effect=SQLAlchemyError("synthetic-profile-error")):
            response = self.client.post(self._url("admin.user_create"),data=fields)
        self.assertEqual(response.status_code,500)
        self.db.expire_all()
        self.assertIsNone(User.get_by_username_or_email(self.db,"atomic-u02"))
        self.assertEqual(self.db.query(User).count(),2)

    def test_editor_cannot_manage_foreign_users_or_open_create_and_csrf_is_required(self):
        create = self._url("admin.user_create")
        account = self._url("admin.user_account", user_id=self.admin_id)
        fields = {"username":"bad-editor", "email":"bad-editor@example.com", "role":"admin",
                  "password":"secure-password", "confirm_password":"secure-password",
                  "firstname":"Имя","surname":"Автор","church_rank":""}
        self._login_as(self.editor_id)
        self.assertEqual(self.client.get(create).status_code,302)
        self.assertEqual(self.client.post(create,data=fields).status_code,302)
        self.assertEqual(self.client.post(account,data={"account-username":"changed","account-email":"changed@example.com",
                                                       "account-role":"editor"}).status_code,302)
        self.db.expire_all()
        self.assertEqual(self.db.get(User,self.admin_id).role,"admin")
        self.assertIsNone(User.get_by_username_or_email(self.db,"bad-editor"))
        self._login_as(self.admin_id)
        self.assertEqual(self.client.post(account,data={"account-username":"self-demoted","account-email":"self@example.com",
                                                       "account-role":"editor"}).status_code,302)
        self.assertEqual(self._fresh(User,self.admin_id).role,"admin")
        old_csrf = self.app.config["WTF_CSRF_ENABLED"]
        self.app.config["WTF_CSRF_ENABLED"] = True
        try:
            self.assertIn(b'csrf_token', self.client.get(create).data)
            self.assertEqual(self.client.post(create,data=fields).status_code,400)
            self.assertEqual(self.client.post(account,data={"account-username":"self-demoted",
                         "account-email":"self@example.com","account-role":"editor"}).status_code,400)
        finally:
            self.app.config["WTF_CSRF_ENABLED"] = old_csrf
        self.assertIsNone(User.get_by_username_or_email(self.db,"bad-editor"))

    def test_quality_modals_are_bounded_and_all_records_remain_reachable(self):
        from bs4 import BeautifulSoup
        stamp=datetime(2026,1,1)
        self.db.add_all([Article(title=f"Проверка {i}",slug=f"quality-{i}",status="draft" if i%3==0 else "published",
            content="" if i%2 else "<p>Текст</p>",created_at=stamp,author_id=self.admin_id)
            for i in range(90)])
        self.db.commit()
        full=Article.get_problematic_articles(self.db,self.admin_id)
        totals=Article.content_quality_stats(self.db,self.admin_id)
        url=self._url("admin.dashboard")
        keys={"empty_content":"empty","no_preview":"no_preview","no_category":"no_category","draft":"draft"}
        for kind,count_key in keys.items():
            expected=[article.id for article in full[kind]]
            self.assertEqual(len(expected),totals[count_key])
            result=[]
            pages=max(1,(len(expected)+24)//25)
            for index in range(1,pages+1):
                response=self.client.get(url,query_string={"quality_kind":kind,"quality_page":index,
                    "research_page":1,"research_type":"assertion","research_status":"pending"})
                self.assertEqual(response.status_code,200)
                page=BeautifulSoup(response.data,"html.parser")
                modal=page.select_one("#quality-"+kind)
                self.assertIn(f"· {len(expected)}",modal.select_one("h2").get_text())
                ids=[int(row.select_one('td[data-label="ID"]').get_text()) for row in modal.select("tbody tr")]
                self.assertLessEqual(len(ids),25)
                self.assertEqual(ids,expected[(index-1)*25:index*25])
                result.extend(ids)
                if index<pages:
                    link=next(a for a in modal.select("a[href]") if a.get_text(strip=True)=="Далее")
                    self.assertIn("research_type=assertion",link["href"])
                    self.assertIn("research_status=pending",link["href"])
            self.assertEqual(result,expected)
            self.assertEqual(len(result),len(set(result)))
        response=self.client.get(url,query_string={"quality_kind":"no_preview","quality_page":999999})
        page=BeautifulSoup(response.data,"html.parser")
        modal=page.select_one("#quality-no_preview")
        ids=[int(row.select_one('td[data-label="ID"]').get_text()) for row in modal.select("tbody tr")]
        self.assertEqual(ids,[row.id for row in full["no_preview"]][((totals["no_preview"]-1)//25)*25:])
        self.assertEqual(Article.content_quality_stats(self.db,self.admin_id),totals)

    def test_research_questions_direct_http_acl_and_version(self):
        from services.legacy_footnotes import refresh_article_citation_suggestions
        self.article.content = "<p>Спорная ссылка [12]</p>"
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.query(ResearchSuggestion).one()
        row_id,version=row.id,row.version
        self.db.commit()
        rule=next(rule for rule in self.app.url_map.iter_rules()
                  if rule.rule.endswith("/research-suggestions") and "GET" in rule.methods)
        url=rule.rule
        self._login_as(self.editor_id)
        self.assertEqual(self.client.get(url,query_string={"article_id":self.article_id}).status_code,403)
        self.assertEqual(self.client.post(f"{url}/{row_id}",json={"action":"reject","expected_version":version,
                         "reason":"Нет доступа"}).status_code,403)
        self._login_as(self.admin_id)
        self.assertEqual(self.client.get(url,query_string={"article_id":self.article_id}).status_code,200)
        result=self.client.post(f"{url}/{row_id}",json={"action":"reject","expected_version":version,"reason":"Проверено"})
        self.assertEqual(result.status_code,200,result.data[:500])
        self.assertEqual(self.client.post(f"{url}/{row_id}",json={"action":"reject","expected_version":version,
                         "reason":"Старый запрос"}).status_code,409)
        self.db.expire_all()
        self.assertEqual(self.db.get(ResearchSuggestion,row_id).decision_history[0]["reason"],"Проверено")

    def test_r06_old_queue_pages_report_total_and_next_cursor(self):
        for i in range(101):
            self.db.add(ResearchSuggestion(article_id=self.article_id,suggestion_type="citation",
                target_key="bracket",payload_json="{}",evidence_text=f"[{i+1}]",fingerprint=f"{i:064x}",
                extractor_version="legacy-footnotes-v1",content_hash="a"*64,status="pending"))
        self.db.commit()
        rule=next(rule for rule in self.app.url_map.iter_rules()
                  if rule.rule.endswith("/research-suggestions") and "GET" in rule.methods)
        url=rule.rule
        first=self.client.get(url,query_string={"article_id":self.article_id,"limit":100}).get_json()
        self.assertEqual(first["total"],101)
        self.assertEqual(len(first["suggestions"]),100)
        second=self.client.get(url,query_string={"article_id":self.article_id,"limit":100,
                                                "after_id":first["next_after_id"]}).get_json()
        self.assertEqual(len(second["suggestions"]),1)
        self.assertIsNone(second["next_after_id"])
        self.assertNotIn(second["suggestions"][0]["id"],[r["id"] for r in first["suggestions"]])


    def test_r06_mixed_legacy_queue_filter_before_limit_and_concurrent_removal(self):
        from components.models import HistoricalEntity,HistoricalAssertionGroup
        entity=HistoricalEntity(kind="person",canonical_name="Лицо",slug="r06-entity",primary_article_id=self.article_id)
        self.db.add(entity);self.db.flush()
        group=HistoricalAssertionGroup(entity_id=entity.id,assertion_type="name",fact_key="r06")
        self.db.add(group);self.db.flush()
        def issue(i,kind,status="pending"):
            return ResearchSuggestion(article_id=self.article_id,suggestion_type=kind,
                assertion_group_id=group.id if kind=="assertion" else None,target_key="bracket",
                payload_json="{}",evidence_text=f"[{i}]",fingerprint=f"{i:064x}",
                extractor_version="legacy-footnotes-v1",content_hash="a"*64,status=status)
        self.db.add_all([issue(i,"assertion") for i in range(1,121)])
        self.db.add_all([issue(i,"citation","deferred" if i%10==0 else "pending") for i in range(121,326)])
        self.article.content="<p>"+" ".join(f"[{i}]" for i in range(121,326))+"</p>"
        self.db.commit()
        rule=next(rule for rule in self.app.url_map.iter_rules()
                  if rule.rule.endswith("/research-suggestions") and "GET" in rule.methods)
        url=rule.rule
        base={"article_id":self.article_id,"legacy":"1","status":"all","limit":100}
        first=self.client.get(url,query_string=base).get_json()
        self.assertEqual((first["total"],len(first["suggestions"])),(205,100))
        self.assertTrue(all(row["suggestion_type"]=="citation" for row in first["suggestions"]))
        # Первый вопрос разрешён другим редактором между двумя страницами.
        old=self.db.get(ResearchSuggestion,first["suggestions"][0]["id"])
        old.status="rejected"; self.db.commit()
        second=self.client.get(url,query_string={**base,"after_id":first["next_after_id"]}).get_json()
        third=self.client.get(url,query_string={**base,"after_id":second["next_after_id"]}).get_json()
        self.assertEqual((second["total"],len(second["suggestions"]),len(third["suggestions"])),(204,100,5))
        self.assertIsNone(third["next_after_id"])
        ids=[r["id"] for page in (first,second,third) for r in page["suggestions"]]
        self.assertEqual(len(set(ids)),205)
        deferred=self.client.get(url,query_string={**base,"status":"deferred"}).get_json()
        self.assertEqual(deferred["total"],20)
        target=third["suggestions"][-1]
        response=self.client.post(f"{url}/{target['id']}",json={"action":"reject","expected_version":target["version"],"reason":"Проверено"})
        self.assertEqual(response.status_code,200,response.data[:200])
        self.assertEqual(self.client.get(url,query_string=base).get_json()["total"],203)


    def test_a022_historical_editor_and_dashboard_without_article_save(self):
        from components.models import HistoricalEntity,ResearchSource,ArticleCitation,HistoricalAssertion
        from services.historical_assertions import create_group,create_assertion,link_alternatives
        self.article.content="<p>Первая дата 1862</p><p>Другая дата 1863</p>"
        entity=HistoricalEntity(kind="person",canonical_name="Исследователь",slug="a022-person",primary_article_id=self.article_id)
        source=ResearchSource(title="Источник для проверки",source_type="archive",fingerprint="a"*64)
        self.db.add_all([entity,source]);self.db.flush()
        self.db.add(ArticleCitation(article_id=self.article_id,source_id=source.id,pages="2"));self.db.flush()
        g=create_group(self.db,self.admin_id,entity.id,"birth_date","Рождение")
        a=create_assertion(self.db,self.admin_id,g.id,value_kind="date",date={"date_qualifier":"exact","start_year":1862})
        b=create_assertion(self.db,self.admin_id,g.id,value_kind="date",date={"date_qualifier":"exact","start_year":1863})
        link_alternatives(self.db,self.admin_id,a.id,b.id,"contradiction",question_article_id=self.article_id,fragment="Первая дата 1862")
        self.db.commit()
        original=(self.article.content,self.article.updated_at,self.article.slug)
        rule=next(rule for rule in self.app.url_map.iter_rules() if rule.rule.endswith("/research-suggestions") and "GET" in rule.methods)
        url=rule.rule
        response=self.client.get(self._url("admin.dashboard"))
        self.assertIn("Требуется научная проверка".encode(),response.data)
        state=self.client.get(url,query_string={"article_id":self.article_id,"mode":"historical"}).get_json()
        self.assertEqual(len(state["groups"][0]["assertions"]),2)
        same=[ResearchSource(title="Одинаковое издание",publication="Ведомости",publication_year=year,
              issue="№ 1",url=f"https://example.test/{year}",source_type="publication",fingerprint=f"{year:064x}") for year in (1900,1901)]
        self.db.add_all(same);self.db.flush();self.db.commit()
        catalog=self.client.get(url,query_string={"article_id":self.article_id,"mode":"choices","kind":"source","q":"Одинаковое издание"}).get_json()["choices"]
        self.assertEqual(len(catalog),2)
        self.assertNotEqual(catalog[0]["label"],catalog[1]["label"])
        self.assertIn("1900",catalog[0]["label"])
        self.assertIn("1901",catalog[1]["label"])
        version=state["groups"][0]["editor_version"]
        def cmd(**data):return self.client.post(url,json={"mode":"historical","article_id":self.article_id,"group_id":g.id,**data})
        first=cmd(operation="evidence",expected_version=version,assertion_id=a.id,evidence={"source_id":source.id,"character":"supports","locator":"Л. 2"})
        self.assertEqual(first.status_code,200,first.data[:500])
        self.assertEqual(cmd(operation="review",expected_version=version,assertion_id=a.id,status="confirmed",reason="Устарело").status_code,409)
        ver=first.get_json()["groups"][0]["editor_version"]
        evidence=first.get_json()["groups"][0]["assertions"][0]["evidence"][0]["id"]
        result=cmd(operation="review",expected_version=ver,assertion_id=a.id,status="confirmed",primary=False,public=False,reason="Проверено",evidence_ids=[evidence])
        self.assertEqual(result.status_code,200,result.data[:500])
        self.db.expire_all()
        self.assertEqual(self.db.get(HistoricalAssertion,a.id).status,"confirmed")
        self.assertFalse(self.db.get(HistoricalAssertion,a.id).is_primary)
        self.assertEqual((self.article.content,self.article.updated_at,self.article.slug),original)
        old=Article(title="Без паспорта",slug="a022-no-profile",content="<p>Старый текст</p>",status="published",author_id=self.admin_id)
        self.db.add(old);self.db.commit();unchanged=(old.content,old.updated_at)
        entity_response=self.client.post(url,json={"mode":"historical","article_id":old.id,"operation":"entity","kind":"person","name":"Историческое имя"})
        self.assertEqual(entity_response.status_code,200)
        created=entity_response.get_json()["entity_id"]
        group_response=self.client.post(url,json={"mode":"historical","article_id":old.id,"operation":"group","entity_id":created,"assertion_type":"name","fact_key":"Имя"})
        self.assertEqual(group_response.status_code,200)
        self.db.expire_all();self.assertEqual((old.content,old.updated_at),unchanged)
        self._login_as(self.editor_id)
        self.assertEqual(self.client.get(url,query_string={"article_id":self.article_id,"mode":"historical"}).status_code,403)
    def test_a025_r01_forged_evidence_after_opening_editor(self):
        from components.models import (HistoricalEntity,ResearchSource,ArticleCitation,HistoricalAssertion,
                                       HistoricalAssertionGroup,AssertionEvidence,AssertionDecision)
        from services.historical_assertions import create_group,create_assertion,add_evidence
        self.article.author_id=self.editor_id
        body=self.article.content
        other=Article(title="Другая статья",slug="r01-other",status="published",
                      content="<p>Другая публикация</p>",author_id=self.admin_id)
        source=ResearchSource(title="Исходный источник",source_type="archive",fingerprint="a"*64)
        new_source=ResearchSource(title="Другой источник",source_type="archive",fingerprint="b"*64)
        entity=HistoricalEntity(kind="person",canonical_name="Исследователь",slug="r01-person",
                                primary_article_id=self.article_id)
        self.db.add_all([other,source,new_source,entity]);self.db.flush()
        exact=ArticleCitation(article_id=other.id,source_id=source.id,pages="2")
        survivor=ArticleCitation(article_id=self.article_id,source_id=source.id,pages="3")
        self.db.add_all([exact,survivor]);self.db.flush()
        group=create_group(self.db,self.editor_id,entity.id,"name","Факт")
        claim=create_assertion(self.db,self.editor_id,group.id,value_kind="text",value_text="Вариант")
        evidence=add_evidence(self.db,self.editor_id,claim.id,source_id=source.id,
                              article_citation_id=exact.id,character="supports",quote="Точная выписка")
        gid,aid,eid,cid,new_source_id=group.id,claim.id,evidence.id,exact.id,new_source.id
        self.db.commit()
        self._login_as(self.editor_id)
        url=next(r.rule for r in self.app.url_map.iter_rules() if r.rule.endswith("/research-suggestions") and "GET" in r.methods)
        def state():
            response=self.client.get(url,query_string={"article_id":self.article_id,"mode":"historical"})
            self.assertEqual(response.status_code,200)
            return response.get_json()["groups"][0]
        opened=state()
        self.assertTrue(opened["assertions"][0]["evidence"][0]["admissible"])
        # Открытый ранее редактор не предоставляет разрешения на запись.
        with self.Session() as mutation:
            citation=mutation.get(ArticleCitation,cid)
            citation.source_id=new_source_id
            mutation.commit()
            self.assertEqual(mutation.get(ArticleCitation,cid,populate_existing=True).source_id,new_source_id)
        current=state()["assertions"][0]["evidence"][0]
        self.assertFalse(current["admissible"])
        self.assertIsNone(current["quote"])
        request={"mode":"historical","article_id":self.article_id,"group_id":gid,
                 "operation":"review","assertion_id":aid,"expected_version":opened["editor_version"],
                 "status":"confirmed","primary":True,"public":True,
                 "reason":"Поддельное основание","evidence_ids":[eid]}
        for actor in (self.editor_id,self.admin_id):
            self._login_as(actor)
            response=self.client.post(url,json=request)
            self.assertEqual(response.status_code,403,response.data)
        self.db.expire_all()
        saved=self.db.get(HistoricalAssertion,aid)
        self.assertEqual((saved.status,saved.is_primary,saved.is_public),("unreviewed",False,False))
        self.assertEqual(self.db.get(HistoricalAssertionGroup,gid).editor_version,opened["editor_version"])
        self.assertEqual(self.db.query(AssertionDecision).count(),0)
        self.assertEqual(self.db.get(AssertionEvidence,eid).article_citation_id,cid)
        self.assertEqual(self.db.get(Article,self.article_id).content,body)
        historic=state()["assertions"][0]["evidence"][0]
        self.assertFalse(historic["admissible"])
        self.assertEqual(historic["quote"],"Точная выписка")

    def test_historical_catalog_page_and_selection(self):
        from components.models import ResearchSource,ArticleCitation
        sources=[ResearchSource(title=f"Ведомости {i:02}",publication_year=1862,source_type="publication",
                   fingerprint=f"{i+1000:064x}") for i in range(35)]
        self.db.add_all(sources);self.db.flush()
        self.db.add_all([ArticleCitation(article_id=self.article_id,source_id=sources[-1].id,pages=str(i)) for i in range(35)])
        self.db.commit()
        url=next(r.rule for r in self.app.url_map.iter_rules() if r.rule.endswith("/research-suggestions") and "GET" in r.methods)
        def get(kind,**kwargs):
            result=self.client.get(url,query_string={"article_id":self.article_id,"mode":"choices","kind":kind,**kwargs})
            self.assertEqual(result.status_code,200,result.data)
            return result.get_json()
        first=get("source",q="1862")
        self.assertEqual(len(first["choices"]),30)
        self.assertEqual(first["next_page"],2)
        second=get("source",q="1862",page=2)
        self.assertEqual(len(second["choices"]),5)
        self.assertIsNone(second["next_page"])
        self.assertEqual(get("source",q="Не существует",selected_id=sources[-1].id)["selected"]["id"],sources[-1].id)
        first=get("article_citation",source_id=sources[-1].id)
        self.assertEqual(first["next_page"],2)
        second=get("article_citation",source_id=sources[-1].id,page=2)
        self.assertEqual(len(second["choices"]),5)
        chosen=second["choices"][-1]
        self.assertEqual(get("article_citation",source_id=sources[-1].id,q="Не найдено",selected_id=chosen["id"])["selected"],chosen)
        self.assertIsNone(get("article_citation",source_id=sources[0].id,selected_id=chosen["id"])["selected"])
        private=Article(title="Чужой черновик",slug="a022-private-citations",status="draft",content="<p>Закрыто</p>",author_id=self.admin_id)
        owned=Article(title="Редактор",slug="a022-editor-citations",status="draft",content="<p>Текст</p>",author_id=self.editor_id)
        self.db.add_all([private,owned]);self.db.flush()
        hidden=ResearchSource(title="Закрытый источник",source_type="archive",fingerprint="d"*64)
        self.db.add(hidden);self.db.flush()
        hidden_cite=ArticleCitation(article_id=private.id,source_id=hidden.id,pages="99")
        self.db.add(hidden_cite);self.db.commit()
        self._login_as(self.editor_id)
        params={"article_id":owned.id,"mode":"choices","kind":"source","selected_id":hidden.id,"q":"Закрытый"}
        inaccessible=self.client.get(url,query_string=params).get_json()
        self.assertEqual(inaccessible["choices"],[])
        self.assertIsNone(inaccessible["selected"])
        inaccessible=self.client.get(url,query_string={**params,"kind":"article_citation","source_id":hidden.id,"selected_id":hidden_cite.id}).get_json()
        self.assertEqual(inaccessible["choices"],[])
        self.assertIsNone(inaccessible["selected"])


    def test_editor_state_query_growth(self):
        import json,time
        from sqlalchemy import event
        from components.models import HistoricalEntity,HistoricalAssertionGroup,HistoricalAssertion,AssertionEvidence,AssertionLink,AssertionDecision,ResearchSource,ArticleCitation
        from services.historical_editor import editor_state
        from services.historical_assertions import list_links
        entity=HistoricalEntity(kind="person",canonical_name="Архив",slug="a022-profile",primary_article_id=self.article_id)
        source=ResearchSource(title="Документы",source_type="archive",fingerprint="f"*64)
        self.article.author_id=self.editor_id
        self.db.add_all([entity,source]);self.db.flush()
        self.db.add(ArticleCitation(article_id=self.article_id,source_id=source.id,pages='1'));self.db.flush()
        def add_group(i):
            group=HistoricalAssertionGroup(entity_id=entity.id,assertion_type="other",fact_key=f"Факт {i}")
            self.db.add(group);self.db.flush()
            rows=[HistoricalAssertion(group_id=group.id,value_kind="text",value_text=f"Вариант {j}") for j in range(8)]
            self.db.add_all(rows);self.db.flush()
            self.db.add_all([AssertionEvidence(assertion_id=a.id,source_id=source.id,character="supports",quote="Доказательство") for a in rows])
            self.db.add(AssertionLink(group_id=group.id,left_id=rows[0].id,right_id=rows[1].id,kind="alternative"))
            self.db.add_all([AssertionDecision(assertion_id=a.id,editor_id=self.editor_id,editor_name='Редактор',
                previous_status='unreviewed',new_status='tentative',previous_primary=False,new_primary=False,
                previous_public=False,new_public=False,argument='Проверено',evidence_snapshot=[]) for a in rows for _ in range(3)])
        measured=[]
        for start,end in ((0,1),(1,20)):
            for i in range(start,end):add_group(i)
            self.db.commit();self.db.expire_all()
            queries=[]
            def trace(*args):queries.append(args[2])
            event.listen(self.engine,"before_cursor_execute",trace)
            try:
                begin=time.perf_counter()
                state=editor_state(self.db,self.editor_id,self.article_id)
                elapsed=(time.perf_counter()-begin)*1000
                measured.append(len(queries))
                before=len(queries)
                for g in state["groups"]:list_links(self.db,self.editor_id,g["id"])
                legacy=len(queries)-before
            finally:event.remove(self.engine,"before_cursor_execute",trace)
            print(f"A022_EDITOR_PROFILE groups={end} queries={measured[-1]} old_link_queries={legacy} ms={elapsed:.2f} bytes={len(json.dumps(state,default=str).encode())}")
            self.assertEqual(len(state["groups"]),end)
        self.assertLessEqual(measured[1],measured[0]+2)

    def test_historical_date_format(self):
        from services.historical_format import format_date
        cases=[
            ({"start_year":1862,"start_month":3,"start_day":15},"15 марта 1862 года"),
            ({"start_year":1862,"start_month":3},"Март 1862 года"),
            ({"start_year":1862},"1862 год"),
            ({"date_qualifier":"circa","start_year":1862},"Около 1862 года"),
            ({"date_qualifier":"before","start_year":1862},"До 1862 года"),
            ({"date_qualifier":"after","start_year":1862},"После 1862 года"),
            ({"date_qualifier":"between","start_year":1862,"end_year":1865},"Между 1862 и 1865 годами"),
            ({"date_qualifier":"unknown"},"Дата неизвестна")]
        for data,expected in cases:
            self.assertEqual(format_date(data),expected)
        self.assertIn("юлианский календарь",format_date({"start_year":1862,"calendar_style":"julian","date_original":"Старая запись"}))

    def test_historical_related_value_labels(self):
        from components.models import HistoricalEntity,HistoricalEvent,HistoricalRelation,HistoricalRelationEvidence
        from services.historical_format import labels_for_values
        self.article.author_id=self.editor_id
        a=HistoricalEntity(kind="person",canonical_name="Архивист",slug="a022-label-a",primary_article_id=self.article_id)
        b=HistoricalEntity(kind="place",canonical_name="Воронеж",slug="a022-label-b",primary_article_id=self.article_id)
        event=HistoricalEvent(event_type="service",title="Служение в приходе",date_qualifier="unknown",origin_article_id=self.article_id)
        self.db.add_all([a,b,event]);self.db.flush()
        relation=HistoricalRelation(source_entity_id=a.id,target_entity_id=b.id,relation_type="located_in")
        self.db.add(relation);self.db.flush()
        self.db.add(HistoricalRelationEvidence(relation_id=relation.id,origin_article_id=self.article_id))
        self.db.commit()
        data=[{"value_kind":"entity","value_entity_id":a.id},{"value_kind":"event","event_id":event.id},
              {"value_kind":"relation","relation_id":relation.id}]
        labels_for_values(self.db,data,self.editor)
        self.assertEqual([x["value_label"] for x in data],["Архивист","Служение в приходе","Архивист — находится в — Воронеж"])
        self.article.status="draft";self.article.author_id=self.admin_id;self.db.commit()
        labels_for_values(self.db,data,self.editor)
        self.assertEqual([x["value_label"] for x in data],["Связанный объект недоступен"]*3)

    def _u014_articles(self):
        own = Article(title="Собственная работа U014", slug="u014-own", status="draft",
                      content="<p>Работа редактора</p>", author_id=self.editor_id, category_id=self.category_id)
        other = Article(title="Чужой черновик U014", slug="u014-other", status="draft",
                        content="<p>Работа другого автора</p>", author_id=self.admin_id, category_id=self.category_id)
        self.db.add_all([own, other])
        self.db.commit()
        return own.id, other.id

    def test_u014_editor_catalog_dashboard_and_category_roles(self):
        own_id, other_id = self._u014_articles()
        self._login_as(self.editor_id)
        response = self.client.get(self._url("admin.articles_list", category_id=self.category_id))
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Собственная работа U014", body)
        self.assertNotIn("Чужой черновик U014", body)
        self.assertNotIn(self._url("admin.categories_edit", category_id=self.category_id), body)
        dashboard = self.client.get(self._url("admin.dashboard")).get_data(as_text=True)
        self.assertIn("Собственная работа U014", dashboard)
        self.assertNotIn("Чужой черновик U014", dashboard)
        self.assertEqual(self.client.get(self._url("admin.categories_create")).status_code, 302)
        from components.models import UserActivity
        before = self.db.query(UserActivity).count()
        response = self.client.post(self._url("admin.categories_create"),
                                    data={"name": "Раздел редактора", "slug": "u014-category"})
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.db.query(Category).filter_by(slug="u014-category").first())
        self.assertEqual(self.db.query(UserActivity).count(), before)
        self._login_as(self.admin_id)
        body = self.client.get(self._url("admin.articles_list", category_id=self.category_id)).get_data(as_text=True)
        self.assertIn("Собственная работа U014", body)
        self.assertIn("Чужой черновик U014", body)

    def test_u014_owned_article_and_history_contract(self):
        own_id, other_id = self._u014_articles()
        self._login_as(self.editor_id)
        self.assertEqual(self.client.get(self._url("admin.articles_edit", article_id=own_id),
                                         follow_redirects=True).status_code, 200)
        self.assertEqual(self.client.get(self._url("admin.article_history", article_id=own_id)).status_code, 200)
        self.assertEqual(self.client.get(self._url("admin.articles_edit", article_id=other_id)).status_code, 404)
        self.assertEqual(self.client.get(self._url("admin.article_history", article_id=other_id)).status_code, 404)
        path = self._url("admin.article_autosave", article_id=own_id,
                         editor_user_id=self.editor_id, version_only=1)
        self.assertEqual(self.client.get(path).status_code, 200)
        path = self._url("admin.article_autosave", article_id=other_id,
                         editor_user_id=self.editor_id, version_only=1)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self._fresh(Article, other_id).status, "draft")

    def test_u014_reference_catalog_has_public_and_owned_articles(self):
        own_id, other_id = self._u014_articles()
        self._login_as(self.editor_id)
        response = self.client.get(self._url("admin.articles_relation_search"))
        self.assertEqual(response.status_code, 200)
        ids = {row["id"] for row in response.json["results"]}
        self.assertIn(own_id, ids)
        self.assertIn(self.article_id, ids)  # опубликованная чужая статья — научная ссылка
        self.assertNotIn(other_id, ids)
        self._login_as(self.admin_id)
        response = self.client.get(self._url("admin.articles_relation_search"))
        self.assertIn(other_id, {row["id"] for row in response.json["results"]})

    def test_u014_existing_reference_is_preserved_when_publication_becomes_draft(self):
        from services.research_data import sync_article_research, build_research_form_context
        own_id, other_id = self._u014_articles()
        own, other = self.db.get(Article, own_id), self.db.get(Article, other_id)
        actor = self.db.get(User, self.editor_id)
        other.status = "published"
        payload = {"profile": {"kind": "article"}, "sources": [], "relations": [
            {"related_article_id": other_id, "relation_type": "associated_with", "note": "Сохранённая связь"}
        ]}
        sync_article_research(self.db, own, payload, actor=actor)
        self.db.commit()
        original = own.outgoing_relations[0]
        original.note = "  Сохранённая связь  "
        original_id = original.id
        other.status = "draft"
        self.db.commit()
        context = build_research_form_context(self.db, own, actor=actor)["research"]
        self.assertEqual(context["relations"][0]["relation_target_title"], "Недоступная связанная статья")
        sync_article_research(self.db, own, payload, actor=actor)
        self.db.commit()
        self.assertEqual([(r.id, r.related_article_id, r.note) for r in own.outgoing_relations],
                         [(original_id, other_id, "  Сохранённая связь  ")])
        # Старые пустые строки также эквивалентны пустому полю формы.
        own.outgoing_relations[0].note = "   "
        self.db.commit()
        payload["relations"][0]["note"] = None
        sync_article_research(self.db, own, payload, actor=actor)
        self.db.commit()
        self.assertEqual([(r.id, r.note) for r in own.outgoing_relations],
                         [(original_id, "   ")])

    def test_u014_presence_scope_for_editor(self):
        own_id, other_id = self._u014_articles()
        rows = [
            {"user_id": self.admin_id, "resource_type": "article", "resource_id": own_id},
            {"user_id": self.admin_id, "resource_type": "article", "resource_id": other_id},
            {"user_id": self.editor_id, "resource_type": "admin-page", "resource_id": None},
        ]
        self._login_as(self.editor_id)
        with patch("views.dashboard.settings.live_state.list_live_state", return_value=rows):
            response = self.client.get(self._url("admin.live_state"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["items"], [rows[0], rows[2]])
            self._login_as(self.admin_id)
            self.assertEqual(self.client.get(self._url("admin.live_state")).json["items"], rows)

    def test_category_create_edit_duplicate_and_delete_guards(self):
        create_url = self._url("admin.categories_create")
        response = self.client.post(
            create_url,
            data={"name": "Новый раздел", "slug": "new-section", "description": "<script>x</script><p>Текст</p>"},
        )
        self.assertEqual(response.status_code, 302)
        created = self.db.query(Category).filter_by(slug="new-section").one()
        created_id = created.id
        self.assertNotIn("script", created.description)

        response = self.client.post(
            self._url("admin.categories_edit", category_id=created_id),
            data={
                "name": "Новый раздел 2",
                "slug": "new-section-2",
                "parent_id": str(self.category_id),
                "description": "<p>Обновлено</p>",
            },
        )
        self.assertEqual(response.status_code, 302)
        created = self._fresh(Category, created_id)
        self.assertEqual(created.name, "Новый раздел 2")
        self.assertEqual(created.parent_id, self.category_id)

        response = self.client.post(
            create_url,
            data={"name": "Дубликат", "slug": "new-section-2"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.query(Category).filter_by(slug="new-section-2").count(), 1)

        blocked = self.client.post(
            self._url("admin.categories_delete", category_id=self.category_id)
        )
        self.assertEqual(blocked.status_code, 302)
        self.assertIsNotNone(self._fresh(Category, self.category_id))

        leaf = Category(name="Пустой", slug="empty-leaf")
        self.db.add(leaf)
        self.db.commit()
        leaf_id = leaf.id
        deleted = self.client.post(self._url("admin.categories_delete", category_id=leaf_id))
        self.assertEqual(deleted.status_code, 302)
        self.assertIsNone(self._fresh(Category, leaf_id))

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

        parent = self._fresh(Category, self.category_id)
        child = Category(name="Child", slug="child", parent=parent)
        self.db.add(child)
        self.db.commit()
        response = self.client.post(
            self._url("admin.categories_edit", category_id=self.category_id),
            data={"name": parent.name, "slug": parent.slug, "parent_id": str(child.id)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self._fresh(Category, self.category_id).parent_id)

    def test_article_create_edit_unpublish_and_soft_delete(self):
        response = self.client.post(
            self._editor_url("admin.articles_create"),
            data={
                "title": "Новая статья",
                "content": "<p>Полный текст</p><script>bad()</script>",
                "slug": "new-article",
                "category_id": str(self.category_id),
                "tags": "История, Архив",
                "status": "published",
                "commemoration_date": "1901-09-13",
                "commemoration_type": "clergy_death",
            },
        )
        self.assertEqual(response.status_code, 302, response.data[:500])
        created = self.db.query(Article).filter_by(slug="new-article").one()
        created_id = created.id
        self.assertNotIn("script", created.content)
        self.assertEqual(created.commemoration_date.isoformat(), "1901-09-13")
        self.assertEqual({tag.name for tag in created.tags}, {"История", "Архив"})

        current_version = created.updated_at.isoformat()
        response = self.client.post(
            self._editor_url("admin.articles_edit", article_id=created_id),
            data={
                "base_updated_at": current_version,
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
        created = self._fresh(Article, created_id)
        self.assertEqual(created.title, "Изменённая статья")
        self.assertEqual(created.status, "draft")
        self.assertIsNone(created.category_id)
        self.assertIsNone(created.commemoration_type)
        self.assertEqual([tag.name for tag in created.tags], ["Архив"])

        response = self.client.post(self._url("admin.articles_delete", article_id=created_id))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._fresh(Article, created_id).status, "deleted")

    def test_indexnow_committed_publication_withdrawal_and_rollback(self):
        from components.models import ArticleRevision
        from setting import config
        from unittest.mock import MagicMock
        base = self.app.config["PUBLIC_BASE_URL"]
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            form = {"title": "Публикация", "content": "<p>Текст</p>", "slug": "indexnow-fixture",
                    "status": "published"}
            response = self.client.post(self._editor_url("admin.articles_create"), data=form)
            self.assertEqual(response.status_code, 302)
            row = self.db.query(Article).filter_by(slug=form["slug"]).one()
            article_id = row.id
            def history_reasons():
                return [r.reason for r in self.db.query(ArticleRevision)
                        .filter_by(article_id=article_id).order_by(ArticleRevision.id)]
            self.assertEqual(["create"], history_reasons())
            canonical = base + self._url("public.article_detail", article_slug=row.slug)
            self.assertEqual(send.call_args.kwargs["json"]["urlList"], [canonical])
            send.reset_mock()
            form["base_updated_at"] = row.updated_at.isoformat()
            response = self.client.post(self._editor_url("admin.articles_edit", article_id=article_id), data=form)
            self.assertEqual(response.status_code, 302)
            send.assert_not_called()
            self.assertEqual(["create"], history_reasons())
            row = self._fresh(Article, article_id)
            form.update(base_updated_at=row.updated_at.isoformat(), title="Не пусто",
                        content="<p><br></p>")
            self.assertEqual(self.client.post(self._editor_url("admin.articles_edit", article_id=article_id),
                                             data=form).status_code, 400)
            send.assert_not_called()
            self.assertEqual(["create"], history_reasons())
            row = self._fresh(Article, article_id)
            from components.models import ArticleCitation, ResearchSource
            source = ResearchSource(title="Источник для снятия публикации", fingerprint="8"*64)
            self.db.add(ArticleCitation(article=row, source=source))
            self.db.commit()
            source_url = base + self._url("public.source_detail", source_id=source.id)
            catalog_url = base + self._url("public.source_catalog")
            form.update(base_updated_at=row.updated_at.isoformat(), content="<p>Текст</p>", status="draft")
            self.assertEqual(self.client.post(self._editor_url("admin.articles_edit", article_id=article_id),
                                             data=form).status_code, 302)
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), {canonical, source_url, catalog_url})
            self.assertEqual(["create", "update"], history_reasons())
            send.reset_mock()
            self.assertEqual(self.client.post(self._url("admin.articles_delete", article_id=article_id)).status_code, 302)
            send.assert_not_called()
            self.assertEqual(["create", "update", "delete"], history_reasons())

    def test_indexnow_research_public_projection_change_only(self):
        from components.models import HistoricalEntity, ResearchSource, ArticleCitation, ArticleProfile
        from services.historical_assertions import create_group, create_assertion, add_evidence
        from setting import config
        from unittest.mock import MagicMock
        entity = HistoricalEntity(kind="person", canonical_name="Персона", slug="indexnow-person",
                                  primary_article_id=self.article_id)
        source = ResearchSource(title="Источник", source_type="archive", fingerprint="9"*64)
        self.db.add_all([entity, source])
        self.db.flush()
        self.db.add(ArticleProfile(article_id=self.article_id, entity_id=entity.id, kind="person"))
        self.db.add(ArticleCitation(article_id=self.article_id, source_id=source.id, pages="1"))
        self.db.flush()
        group = create_group(self.db, self.admin_id, entity.id, "name", "Имя")
        assertion = create_assertion(self.db, self.admin_id, group.id, value_kind="text",
                                     value_text="Историческое имя", origin_article_id=self.article_id)
        proof = add_evidence(self.db, self.admin_id, assertion.id, source_id=source.id, character="supports")
        self.db.commit()
        group_id, assertion_id, proof_id = group.id, assertion.id, proof.id
        rule = next(rule for rule in self.app.url_map.iter_rules()
                    if rule.rule.endswith("/research-suggestions") and "POST" in rule.methods)
        base = self.app.config["PUBLIC_BASE_URL"]
        article_url = base + self._url("public.article_detail_with_category",
                                      category_slug="churches", article_slug="old-article")
        entity_url = base + self._url("public.person_detail", entity_slug=entity.slug)
        original = (self.article.content, self.article.updated_at)
        def change(public, version):
            return self.client.post(rule.rule, json={
                "mode": "historical", "operation": "review", "article_id": self.article_id,
                "group_id": group_id, "assertion_id": assertion_id, "expected_version": version,
                "status": "confirmed", "public": public, "reason": "Проверка", "evidence_ids": [proof_id],
            })
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            version = group.editor_version
            response = change(False, version)
            self.assertEqual(response.status_code, 200, response.data[:500])
            send.assert_not_called()
            version = response.get_json()["groups"][0]["editor_version"]
            response = change(True, version)
            self.assertEqual(response.status_code, 200, response.data[:500])
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), {article_url, entity_url})
            send.reset_mock()
            self.assertEqual(change(False, version).status_code, 409)
            send.assert_not_called()
            version = response.get_json()["groups"][0]["editor_version"]
            response = change(False, version)
            self.assertEqual(response.status_code, 200, response.data[:500])
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), {article_url, entity_url})
        self.assertEqual(original, (self._fresh(Article, self.article_id).content, self.article.updated_at))

    def test_article_validation_and_missing_entities_have_safe_responses(self):
        response = self.client.post(
            self._editor_url("admin.articles_create"),
            data={"title": "Без текста", "content": "<p><br></p>", "slug": "empty", "status": "published"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.db.query(Article).filter_by(slug="empty").first())

        response = self.client.post(
            self._editor_url("admin.articles_create"),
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

    def _article_edit_data(self, **extra):
        article = self._fresh(Article, self.article_id)
        return {
            "base_updated_at": article.updated_at.isoformat(),
            "title": "Изменение",
            "content": "<p>Текст</p>",
            "slug": article.slug,
            "status": "published",
            **extra,
        }

    def _preview_upload(self):
        data = BytesIO()
        Image.new("RGB", (16, 16), "white").save(data, "PNG")
        data.seek(0)
        return data, "cover.png"

    def test_article_save_rollback_preserves_original_preview_and_removes_new_file(self):
        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            old = Path(folder) / "old.webp"
            old.write_bytes(b"old")
            article = self._fresh(Article, self.article_id)
            article.preview_image = old.name
            self.db.commit()
            data = self._article_edit_data(remove_preview="1", preview=self._preview_upload())
            with patch("views.dashboard.articles.views.sync_article_research",
                       side_effect=RuntimeError("database failure")):
                response = self.client.post(self._editor_url("admin.articles_edit", article_id=self.article_id),
                                            data=data)
            self.assertEqual(response.status_code, 500)
            article = self._fresh(Article, self.article_id)
            self.assertEqual(article.title, "Старая статья")
            self.assertEqual(article.preview_image, old.name)
            self.assertEqual(list(Path(folder).iterdir()), [old])

    def test_file_failure_and_post_commit_index_failure_are_distinct(self):
        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            old = Path(folder) / "old.webp"
            old.write_bytes(b"old")
            article = self._fresh(Article, self.article_id)
            article.preview_image = old.name
            self.db.commit()
            with patch("views.dashboard.articles.views.save_preview_image", side_effect=OSError("disk full")):
                response = self.client.post(self._editor_url("admin.articles_edit", article_id=self.article_id),
                                            data=self._article_edit_data(remove_preview="1", preview=self._preview_upload()))
            self.assertEqual(response.status_code, 500)
            self.assertEqual(self._fresh(Article, self.article_id).preview_image, old.name)
            with patch("views.dashboard.articles.views.add_article_to_index", side_effect=RuntimeError("index unavailable")):
                response = self.client.post(self._editor_url("admin.articles_edit", article_id=self.article_id),
                                            data=self._article_edit_data(preview=self._preview_upload()))
            self.assertEqual(response.status_code, 302)
            article = self._fresh(Article, self.article_id)
            self.assertEqual(article.title, "Изменение")
            self.assertNotEqual(article.preview_image, old.name)
            self.assertTrue((Path(folder) / article.preview_image).is_file())
            self.assertTrue(old.is_file())  # Available for revision restore.

    def test_create_cleans_failed_upload_but_keeps_committed_preview_on_index_failure(self):
        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            url = self._editor_url("admin.articles_create")
            fields = {"title": "Новая", "content": "<p>Текст</p>", "status": "published"}
            failed = self.client.post(url, data={
                **fields, "slug": self.article.slug, "preview": self._preview_upload()})
            self.assertEqual(failed.status_code, 500)
            self.assertEqual(list(Path(folder).iterdir()), [])
            with patch("views.dashboard.articles.views.add_article_to_index", side_effect=RuntimeError("offline")):
                saved = self.client.post(url, data={
                    **fields, "slug": "new-preview-test", "preview": self._preview_upload()})
            self.assertEqual(saved.status_code, 302)
            article = self.db.query(Article).filter_by(slug="new-preview-test").one()
            self.assertTrue((Path(folder) / article.preview_image).is_file())

    def test_published_article_automatically_generates_and_replaces_missing_cover(self):
        from utils.image_processor import preview_image_is_valid

        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            create = self._editor_url("admin.articles_create")
            fields = {"title": "Автоматическая обложка", "content": "<p>Текст</p>",
                      "status": "published", "slug": "auto-cover"}
            # Даже если checkbox для черновика не передан.
            self.assertEqual(self.client.post(create, data=fields).status_code, 302)
            row = self.db.query(Article).filter_by(slug="auto-cover").one()
            self.assertTrue(preview_image_is_valid(row.preview_image))
            with Image.open(Path(folder) / row.preview_image) as cover:
                self.assertEqual((cover.format, cover.size), ("WEBP", (1600, 900)))
            edit = self._editor_url("admin.articles_edit", article_id=row.id)

            def save(**extra):
                current = self._fresh(Article, row.id)
                data = {**fields, "base_updated_at": current.updated_at.isoformat(), **extra}
                self.assertEqual(self.client.post(edit, data=data).status_code, 302)
                return self._fresh(Article, row.id).preview_image

            # Загрузка имеет приоритет; изменение текста сохраняет файл; удаление
            # заменяет его обложкой, старый файл доступен историческим версиям.
            original = save(preview=self._preview_upload(), remove_preview="1")
            self.assertTrue(preview_image_is_valid(original))
            original_bytes = (Path(folder) / original).read_bytes()
            self.assertEqual(save(title="Новый заголовок"), original)
            self.assertEqual((Path(folder) / original).read_bytes(), original_bytes)
            replacement = save(remove_preview="1")
            self.assertNotEqual(replacement, original)
            self.assertTrue(preview_image_is_valid(replacement))
            with Image.open(Path(folder) / replacement) as cover:
                self.assertEqual((cover.format, cover.size), ("WEBP", (1600, 900)))
            self.assertEqual((Path(folder) / original).read_bytes(), original_bytes)

    def test_draft_generates_cover_and_publication_preserves_it(self):
        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            fields = {"title": "Черновик", "content": "<p>Текст</p>",
                      "status": "draft", "slug": "draft-cover"}
            self.assertEqual(self.client.post(self._editor_url("admin.articles_create"), data=fields).status_code, 302)
            row = self.db.query(Article).filter_by(slug="draft-cover").one()
            original = row.preview_image
            self.assertTrue((Path(folder) / original).is_file())
            edit = self._editor_url("admin.articles_edit", article_id=row.id)
            self.assertEqual(self.client.post(edit, data={**fields, "status": "published",
                "base_updated_at": row.updated_at.isoformat()}).status_code, 302)
            self.assertEqual(self._fresh(Article, row.id).preview_image, original)

    def test_cover_failure_is_visible_on_dashboard_only_while_unresolved(self):
        from bs4 import BeautifulSoup

        dashboard = self._url("admin.dashboard")
        def card():
            response = self.client.get(dashboard)
            self.assertEqual(response.status_code, 200)
            return BeautifulSoup(response.data, "html.parser").select_one(
                ".quality-card[onclick=\"openModal('quality-no_preview')\"]")

        with TemporaryDirectory() as folder, patch("setting.config.UPLOAD_FOLDER", folder):
            # Единственная исходная статья без превью сохраняется обычным POST.
            edit = self._editor_url("admin.articles_edit", article_id=self.article_id)
            self.assertEqual(self.client.post(edit, data=self._article_edit_data()).status_code, 302)
            self.assertIsNone(card())
            with patch("utils.image_processor.generate_article_preview", side_effect=OSError("disk full")):
                # При неудачной замене старая валидная обложка сохраняется.
                previous = self._fresh(Article, self.article_id).preview_image
                self.assertEqual(self.client.post(edit, data=self._article_edit_data(remove_preview="1")).status_code, 302)
                self.assertEqual(self._fresh(Article, self.article_id).preview_image, previous)
                self.assertIsNone(card())
                # Реальная потеря исходной обложки возвращает диагностику.
                (Path(folder) / previous).unlink()
                response = self.client.post(edit, data=self._article_edit_data(remove_preview="1"))
                self.assertEqual(response.status_code, 302)
            with self.client.session_transaction() as sess:
                self.assertTrue(any("Не удалось создать автоматическое превью" in m for _, m in sess["_flashes"]))
            self.assertIsNone(self._fresh(Article, self.article_id).preview_image)
            diagnostic = card()
            self.assertIsNotNone(diagnostic)
            self.assertEqual(diagnostic.select_one(".value").get_text(strip=True), "1")
            response = self.client.get(dashboard, query_string={"quality_kind": "no_preview"})
            modal = BeautifulSoup(response.data, "html.parser").select_one("#quality-no_preview")
            self.assertIn(str(self.article_id), modal.select_one('td[data-label="ID"]').get_text(strip=True))
            self.assertEqual(self.client.post(edit, data=self._article_edit_data()).status_code, 302)
            self.assertIsNone(card())

    def test_create_and_edit_share_content_and_status_validation(self):
        create_url = self._editor_url("admin.articles_create")
        edit_url = self._editor_url("admin.articles_edit", article_id=self.article_id)
        for status, content in (("published", "<p>&nbsp;</p>"), ("invalid", "text")):
            with self.subTest(status=status):
                response = self.client.post(create_url, data={
                    "title": "Invalid", "slug": "invalid-test", "status": status, "content": content})
                self.assertEqual(response.status_code, 400)
                response = self.client.post(edit_url, data=self._article_edit_data(status=status, content=content))
                self.assertEqual(response.status_code, 400)
        response = self.client.post(edit_url, data=self._article_edit_data(status="draft", content=""))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._fresh(Article, self.article_id).status, "draft")

    def test_user_profile_password_self_block_guard_and_legacy_delete_alias(self):
        edit_url = self._url("admin.user_edit", user_id=self.editor_id)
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
        editor = self._fresh(User, self.editor_id)
        self.assertEqual(editor.user_data["firstname"], "Пётр")
        self.assertEqual(editor.user_data["church_rank"], "priest")

        response = self.client.post(
            self._url("admin.user_change_password", user_id=self.editor_id),
            data={"password": "new-password", "confirm_password": "new-password"},
        )
        self.assertEqual(response.status_code, 302)
        reset = self._fresh(User, self.editor_id)
        self.assertTrue(reset.check_password("new-password"))
        self.assertTrue(reset.must_change_password)
        self.assertEqual(reset.session_version, 1)

        own_delete = self.client.post(self._url("admin.user_delete", user_id=self.admin_id))
        self.assertEqual(own_delete.status_code, 302)
        self.assertIsNotNone(self._fresh(User, self.admin_id))

        other_delete = self.client.post(self._url("admin.user_delete", user_id=self.editor_id))
        self.assertEqual(other_delete.status_code, 302)
        blocked = self._fresh(User, self.editor_id)
        self.assertTrue(blocked.is_blocked)
        self.assertEqual(blocked.session_version, 2)
        self.assertEqual(blocked.user_data["firstname"], "Пётр")

    def test_admin_reset_requires_another_panel_ready_admin(self):
        from components.models import UserActivity

        # Второй администратор пока завершает первичную настройку.
        other = self._fresh(User, self.editor_id)
        other.role = "admin"
        other.must_change_password = True
        self.db.commit()
        original = self._fresh(User, self.admin_id)
        old_hash, old_version = original.hash_password, original.session_version
        path = self._url("admin.user_change_password", user_id=self.admin_id)
        fields = {"password": "new-temporary", "confirm_password": "new-temporary"}
        rejected = self.client.post(path, data=fields)
        self.assertEqual(rejected.status_code, 302)
        self.assertEqual(rejected.location, self._url("admin.user_edit", user_id=self.admin_id))
        saved = self._fresh(User, self.admin_id)
        self.assertEqual((saved.hash_password, saved.session_version), (old_hash, old_version))
        self.assertTrue(saved.has_access)
        self.assertEqual(self.db.query(UserActivity).filter_by(action="user.password").count(), 0)

        # После завершения первичной настройки резервный администратор готов.
        other = self._fresh(User, self.editor_id)
        other.must_change_password = False
        self.db.commit()
        accepted = self.client.post(path, data=fields)
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(accepted.location, self._url("auth.login"))
        saved = self._fresh(User, self.admin_id)
        self.assertTrue(saved.must_change_password)
        self.assertEqual(saved.session_version, old_version + 1)
        self.assertTrue(self._fresh(User, self.editor_id).has_access)
        event = self.db.query(UserActivity).filter_by(action="user.password").one()
        self.assertEqual((event.user_id, event.entity_id), (self.admin_id, self.admin_id))

    def test_lifecycle_audit_records_only_committed_changes(self):
        from components.models import UserActivity

        def count(action):
            return self.db.query(UserActivity).filter_by(action=action).count()

        self.assertEqual(self.client.post(self._url("admin.user_block", user_id=self.admin_id)).status_code, 302)
        self.assertEqual(count("user.block"), 0)
        block = self._url("admin.user_block", user_id=self.editor_id)
        unblock = self._url("admin.user_unblock", user_id=self.editor_id)
        self.assertEqual(self.client.post(block).status_code, 302)
        self.assertEqual(count("user.block"), 1)
        self.assertEqual(self.client.post(block).status_code, 302)
        self.assertEqual(count("user.block"), 1)
        self.assertEqual(self.client.post(unblock).status_code, 302)
        self.assertEqual(self.client.post(unblock).status_code, 302)
        self.assertEqual(count("user.unblock"), 1)
        reset = self._url("admin.user_change_password", user_id=self.editor_id)
        unchanged = {"password": "editor-password", "confirm_password": "editor-password"}
        self.assertEqual(self.client.post(reset, data=unchanged).status_code, 302)
        self.assertEqual(count("user.password"), 0)
        changed = {"password": "new-temporary", "confirm_password": "new-temporary"}
        self.assertEqual(self.client.post(reset, data=changed).status_code, 302)
        self.assertEqual(count("user.password"), 1)
        self.assertTrue(self._fresh(User, self.editor_id).must_change_password)
        self.assertEqual(count("user.sessions.revoke"), 3)

    def test_u015_audit_account_changes_and_noop(self):
        from components.models import UserActivity
        from json import dumps
        fields = {"account-username": "renamed-editor", "account-email": "renamed@example.com",
                  "account-role": "admin"}
        path = self._url("admin.user_account", user_id=self.editor_id)
        self.assertEqual(self.client.post(path, data=fields).status_code, 302)
        self.assertEqual(self.client.post(path, data=fields).status_code, 302)
        rows = self.db.query(UserActivity).filter_by(entity_id=self.editor_id, entity_type="user").all()
        by_action = {row.action: row for row in rows}
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(by_action), {"user.update", "user.role", "user.sessions.revoke"})
        self.assertEqual(by_action["user.role"].changes, {"role_before": "editor", "role_after": "admin"})
        self.assertEqual(by_action["user.update"].changes, {"username_changed": True, "email_changed": True})
        self.assertTrue(all(row.user_id == self.admin_id for row in rows))
        current = self._fresh(User, self.editor_id)
        self.assertEqual(current.session_version, 1)
        for secret in ("renamed@example.com", current.hash_password, "editor-password"):
            self.assertNotIn(secret, dumps([r.changes for r in rows]))

    def test_u015_registration_audit_is_atomic_even_with_existing_session(self):
        from components.models import UserActivity
        from setting import config
        path = self._url("auth.register")
        fields = {"username": "registered-editor", "email": "registered@example.com",
                  "password": "synthetic-password", "confirm_password": "synthetic-password",
                  "firstname": "Имя", "surname": "Автор", "church_rank": ""}
        # self.client уже имеет действующий административный сеанс.
        with patch.object(config, "REGISTRATION_ENABLED", False):
            self.assertEqual(self.client.post(path, data=fields).status_code, 302)
            self.assertEqual(0, self.db.query(UserActivity).count())
        with patch.object(config, "REGISTRATION_ENABLED", True):
            self.assertEqual(self.client.post(path, data={**fields, "email": "invalid"}).status_code, 400)
            self.assertEqual(0, self.db.query(UserActivity).count())
            with patch("views.dashboard.home.views.stage_user_activity", side_effect=ValueError("test rollback")) as stage:
                self.assertEqual(self.client.post(path, data=fields).status_code, 400)
                stage.assert_called_once()
            self.assertIsNone(User.get_by_username_or_email(self.db, fields["username"]))
            self.assertEqual(0, self.db.query(UserActivity).count())
            self.assertEqual(self.client.post(path, data=fields).status_code, 302)
            # Повторный отказ не создаёт ещё одну запись.
            self.assertEqual(self.client.post(path, data=fields).status_code, 400)
        user = User.get_by_username_or_email(self.db, fields["username"])
        self.assertIsNotNone(user)
        rows = self.db.query(UserActivity).all()
        self.assertEqual(1, len(rows))
        self.assertEqual(("user.register", user.id, user.id), (rows[0].action, rows[0].user_id, rows[0].entity_id))

    def test_u015_audit_failure_rolls_back_lifecycle(self):
        from components.models import UserActivity
        from sqlalchemy import event
        from sqlalchemy.exc import SQLAlchemyError
        current = self._fresh(User, self.editor_id)
        original = (current.role, current.session_version, current.hash_password, current.is_blocked)
        def fail_audit(mapper, connection, target):
            raise SQLAlchemyError("synthetic audit write failure")
        event.listen(UserActivity, "before_insert", fail_audit)
        try:
            self.assertEqual(self.client.post(self._url("admin.user_block", user_id=self.editor_id)).status_code, 500)
            self.assertEqual(self.client.post(self._url("admin.user_change_password", user_id=self.editor_id),
                            data={"password": "synthetic-new-password", "confirm_password": "synthetic-new-password"}).status_code, 500)
            self.assertEqual(self.client.post(self._url("admin.user_account", user_id=self.editor_id),
                            data={"account-username": "renamed-editor", "account-email": "renamed@example.com",
                                  "account-role": "admin"}).status_code, 500)
            self.assertEqual(self.client.post(self._url("admin.user_create"), data={
                "username":"audit-rollback", "email":"audit-rollback@example.com", "role":"editor",
                "password":"synthetic-password", "confirm_password":"synthetic-password",
                "firstname":"Имя", "surname":"Автор", "church_rank":""}).status_code, 500)
        finally:
            event.remove(UserActivity, "before_insert", fail_audit)
        current = self._fresh(User, self.editor_id)
        self.assertEqual((current.role, current.session_version, current.hash_password, current.is_blocked), original)
        self.assertEqual(self.db.query(UserActivity).count(), 0)
        self.assertIsNone(User.get_by_username_or_email(self.db, "audit-rollback"))

    def test_user_invalid_profile_password_and_missing_user(self):
        response = self.client.post(
            self._url("admin.user_edit", user_id=self.editor_id),
            data={"firstname": "", "surname": ""},
        )
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            self._url("admin.user_change_password", user_id=self.editor_id),
            data={"password": "short", "confirm_password": "different"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self._fresh(User, self.editor_id).check_password("short"))

        self.assertEqual(self.client.get(self._url("admin.user_edit", user_id=999999)).status_code, 404)
        self.assertEqual(self.client.post(self._url("admin.user_delete", user_id=999999)).status_code, 404)
        self.assertEqual(self.client.post(self._url("admin.user_unblock", user_id=999999)).status_code, 404)

    def _login_client(self, login, password):
        client = self.app.test_client()
        with patch("views.dashboard.home.views._get_login_attempts", return_value=0):
            result = client.post(self._url("auth.login"), data={
                "username_or_email":login, "password":password})
        return client, result

    def test_account_status_preserves_author_and_history_and_reopens_only_fresh_login(self):
        from components.models import UserActivity
        article = self._fresh(Article, self.article_id)
        article.author_id = self.editor_id
        self.db.add(UserActivity(user_id=self.editor_id, username="editoruser", action="article.create",
                                 entity_type="article", entity_id=self.article_id, description="История"))
        self.db.commit()
        author_id, content = article.author_id, article.content
        editor, response = self._login_client("editoruser", "editor-password")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(editor.get(self._url("admin.dashboard")).status_code, 200)
        self.assertEqual(self.client.post(self._url("admin.user_block", user_id=self.editor_id)).status_code, 302)
        self.assertTrue(self._fresh(User, self.editor_id).is_blocked)
        self.assertIn(self._url("auth.login"), editor.get(self._url("admin.dashboard")).location)
        _, blocked_login = self._login_client("editoruser", "editor-password")
        self.assertEqual(blocked_login.status_code, 401)
        self.assertEqual(self.client.post(self._url("admin.user_unblock", user_id=self.editor_id)).status_code, 302)
        self.assertFalse(self._fresh(User, self.editor_id).is_blocked)
        self.assertIn(self._url("auth.login"), editor.get(self._url("admin.dashboard")).location)
        editor_new, fresh_login = self._login_client("editoruser", "editor-password")
        self.assertEqual(fresh_login.status_code, 302)
        self.assertEqual(editor_new.get(self._url("admin.dashboard")).status_code, 200)
        restored = self._fresh(Article, self.article_id)
        self.assertEqual((restored.author_id, restored.content), (author_id,content))
        self.assertEqual(self.db.query(UserActivity).filter_by(user_id=author_id,action="article.create").one().description,"История")

    def test_admin_reset_routes_to_required_password_change_and_new_session(self):
        editor, result = self._login_client("editoruser", "editor-password")
        self.assertEqual(result.status_code, 302)
        path = self._url("admin.user_change_password", user_id=self.editor_id)
        self.assertEqual(self.client.post(path, data={"password":"new-temporary", "confirm_password":"new-temporary"}).status_code, 302)
        self.assertIn(self._url("auth.login"), editor.get(self._url("admin.dashboard")).location)
        _, previous_login = self._login_client("editoruser", "editor-password")
        self.assertEqual(previous_login.status_code, 401)
        pending, login = self._login_client("editoruser", "new-temporary")
        change = self._url("auth.change_password")
        self.assertEqual(login.location,change)
        self.assertEqual(pending.get(self._url("admin.dashboard")).location,change)
        self.assertIn("Установите свой пароль".encode(),pending.get(change).data)
        self.assertEqual(pending.post(change,data={"current_password":"new-temporary","password":"new-temporary","confirm_password":"new-temporary"}).status_code,400)
        self.assertTrue(self._fresh(User,self.editor_id).must_change_password)
        final = pending.post(change,data={"current_password":"new-temporary","password":"my-normal-password","confirm_password":"my-normal-password"})
        self.assertEqual(final.location,self._url("admin.dashboard"))
        self.assertFalse(self._fresh(User,self.editor_id).must_change_password)
        self.assertEqual(self._fresh(User,self.editor_id).session_version,2)
        self.assertEqual(pending.get(self._url("admin.dashboard")).status_code,200)
        _, old_temp = self._login_client("editoruser", "new-temporary")
        self.assertEqual(old_temp.status_code,401)
        _, current = self._login_client("editoruser", "my-normal-password")
        self.assertEqual(current.status_code,302)

    def test_own_password_change_signs_out_previous_session_and_role_revision(self):
        first,_ = self._login_client("editoruser", "editor-password")
        second,_ = self._login_client("editoruser", "editor-password")
        change = self._url("auth.change_password")
        result = first.post(change,data={"current_password":"editor-password","password":"new-editor-password","confirm_password":"new-editor-password"})
        self.assertEqual(result.status_code,302)
        self.assertEqual(first.get(self._url("admin.dashboard")).status_code,200)
        from components.models import UserActivity

        stale = second.post(change, data={
            "current_password": "editor-password", "password": "unapplied-password",
            "confirm_password": "unapplied-password",
        })
        self.assertIn(self._url("auth.login"), stale.location)
        self.assertEqual(self.db.query(UserActivity).filter_by(action="user.password").count(), 1)
        # Обычное назначение роли через существующую форму отзывает сеансы.
        old = self._fresh(User,self.editor_id)
        previous_version=old.session_version
        response=self.client.post(self._url("admin.user_account",user_id=self.editor_id),data={
            "account-username":old.username,"account-email":"editor@example.com","account-role":"admin"})
        self.assertEqual(response.status_code,302)
        changed = self._fresh(User,self.editor_id)
        self.assertEqual(changed.role,"admin")
        self.assertEqual(changed.session_version,previous_version+1)
        self.assertIn(self._url("auth.login"),first.get(self._url("admin.dashboard")).location)
        fresh, response = self._login_client("editoruser","new-editor-password")
        self.assertEqual(response.status_code,302)
        self.assertEqual(fresh.get(self._url("admin.users_list")).status_code,200)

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
            self.assertEqual(sess.get("user_id"), self.admin_id)

        logout = self.client.post(self._url("auth.logout"))
        self.assertEqual(logout.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertNotIn("user_id", sess)


if __name__ == "__main__":
    unittest.main()

