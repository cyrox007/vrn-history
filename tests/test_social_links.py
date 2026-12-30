"""Public and admin routes for the two official social links."""
import unittest
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import url_for
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import SocialLinks, User, UserActivity
from components.models.social_links import DEFAULT_TELEGRAM, DEFAULT_VK
from components.models.user import default_user_data
from database import Base
from services.social_links import public_social_links


class SocialLinksTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=False,
                               CANONICAL_HOST_REDIRECT_ENABLED=False)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                                    poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.ids = {}
        for role in ("admin", "editor", "researcher"):
            user = User(username=role, email=f"{role}@example.test",
                        hash_password="unused", role=role, user_data=default_user_data())
            user.set_password("synthetic-test-password")
            self.db.add(user)
            self.db.flush()
            self.ids[role] = user.id
        self.db.commit()
        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(patch("components.decorators.auth.db_session", self.db))
        self.client = self.app.test_client()
        self.public = self.app.test_client()
        with self.app.test_request_context("/"):
            self.path = url_for("admin.social_links")

    def tearDown(self):
        self.stack.close()
        self.db.close()
        self.engine.dispose()

    def login(self, role):
        with self.client.session_transaction() as session:
            session["user_id"] = self.ids[role]

    def form(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.data, "html.parser")
        return doc, doc.select_one('input[name="csrf_token"]')["value"]

    def links(self, path="/"):
        response = self.public.get(path)
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.data, "html.parser")
        links = doc.select(".sub_header__social a")
        for link in links:
            self.assertEqual(link["target"], "_blank")
            self.assertEqual(set(link["rel"]), {"noopener", "noreferrer"})
            self.assertTrue(link.img["alt"])
        return [link["href"] for link in links]

    def save(self, telegram, vk, csrf):
        return self.client.post(self.path, data={"telegram": telegram, "vk": vk, "csrf_token": csrf})

    def test_default_save_clear_and_audit(self):
        self.assertEqual(self.links(), [DEFAULT_TELEGRAM, DEFAULT_VK])
        self.login("admin")
        doc, csrf = self.form()
        self.assertEqual(doc.select_one("#telegram")["value"], DEFAULT_TELEGRAM)
        self.assertEqual(doc.select_one("#vk")["value"], DEFAULT_VK)
        self.assertEqual(self.save(" https://t.me/fixture_channel ", "https://vk.com/fixture.page", csrf).status_code, 302)
        self.assertEqual(self.links(), ["https://t.me/fixture_channel", "https://vk.com/fixture.page"])
        self.assertEqual(self.links("/calendar/"), ["https://t.me/fixture_channel", "https://vk.com/fixture.page"])
        self.assertEqual(self.save("", "https://vk.com/fixture.page", csrf).status_code, 302)
        self.assertEqual(self.links(), ["https://vk.com/fixture.page"])
        self.assertEqual(self.save(" ", "", csrf).status_code, 302)
        self.assertEqual(self.links(), [])
        self.assertEqual(self.save("", "", csrf).status_code, 302)
        self.assertEqual(self.db.scalar(select(SocialLinks.telegram_url)), "")
        events = self.db.scalars(select(UserActivity).where(UserActivity.action == "settings.social_links")).all()
        self.assertEqual(len(events), 3)

    def test_no_partial_save_invalid_or_missing_csrf(self):
        self.login("admin")
        _, csrf = self.form()
        for bad in ("javascript:alert(1)", "http://t.me/ok", "https://t.me.evil.test/ok",
                    "https://t.me@evil.test/ok", "https://t.me/ok?url=https://evil.test",
                    "https://t.me/ok#fragment", "https://t.me/ok\\evil", "https://t.me/%2Fok",
                    "https://t.me/ok\nfoo", "https://t.me:443/ok"):
            with self.subTest(bad=bad):
                self.assertEqual(self.save(bad, "https://vk.com/fixture", csrf).status_code, 400)
        for bad in ("https://vk.com/away.php", "https://vk.com/away.php?to=https://evil.test",
                    "https://evil.test/vk.com/ok", "https://vk.com/ok/path"):
            with self.subTest(bad=bad):
                self.assertEqual(self.save("https://t.me/fixture", bad, csrf).status_code, 400)
        self.assertEqual(self.save("", "", "").status_code, 400)
        self.assertEqual(self.client.post(self.path, data={"telegram": "", "csrf_token": csrf}).status_code, 400)
        self.assertEqual(self.links(), [DEFAULT_TELEGRAM, DEFAULT_VK])
        self.assertEqual(self.db.scalars(select(UserActivity).where(UserActivity.action == "settings.social_links")).all(), [])

    def test_role_denied_does_not_change_links(self):
        self.app.config["WTF_CSRF_ENABLED"] = False  # isolate authorization from CSRF
        for role, expected in (("editor", 302), ("researcher", 403)):
            self.login(role)
            self.assertEqual(self.client.get(self.path).status_code, expected)
            self.assertEqual(self.client.post(self.path, data={"telegram": "", "vk": ""}).status_code, expected)
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get(self.path).status_code, 302)
        self.assertEqual(self.client.post(self.path, data={"telegram": "", "vk": ""}).status_code, 302)
        self.assertEqual(self.links(), [DEFAULT_TELEGRAM, DEFAULT_VK])

    def test_out_of_band_invalid_link_fails_closed(self):
        row = self.db.get(SocialLinks, 1)
        row.telegram_url = "https://malicious.test/profile"
        self.db.commit()
        self.assertEqual(self.links(), [DEFAULT_VK])

    def test_error_pages_do_not_resurrect_links_or_query_closed_session(self):
        self.login("admin")
        _, csrf = self.form()
        self.assertEqual(self.save("", "", csrf).status_code, 302)
        self.assertEqual(self.links(), [])
        with self.app.test_request_context("/"):
            self.assertEqual(public_social_links(), {})
        # Unknown route has no DB context; missing category uses get_session
        # and subsequently closes it before the error template renders.
        with patch.object(self.db, "get", wraps=self.db.get) as read:
            for path in ("/not/a/real/route/404", "/category/nonexistent-category"):
                response = self.public.get(path)
                self.assertEqual(response.status_code, 404)
                doc = BeautifulSoup(response.data, "html.parser")
                self.assertIn("404", doc.h1.get_text())
                self.assertEqual(doc.select(".sub_header__social a"), [])
                self.assertNotIn(DEFAULT_TELEGRAM, response.get_data(as_text=True))
                self.assertNotIn(DEFAULT_VK, response.get_data(as_text=True))
            self.assertFalse(any(args and args[0] is SocialLinks for args, _ in read.call_args_list))

    def test_missing_settings_row_does_not_restore_default_urls(self):
        self.db.delete(self.db.get(SocialLinks, 1))
        self.db.commit()
        self.assertEqual(self.links(), [])
        self.login("admin")
        self.assertEqual(self.client.get(self.path).status_code, 503)

    def test_404_and_500_with_actual_unavailable_database(self):
        # A read-only SQLite URI targeting a nonexistent file produces a real
        # DBAPI connection error. It cannot create a database or touch data.
        with TemporaryDirectory() as directory:
            engine = create_engine(f"sqlite:///file:{directory}/nonexistent.db?mode=ro&uri=true")
            attempts = []

            @event.listens_for(engine, "do_connect")
            def count_attempt(dialect, conn_rec, cargs, cparams):
                attempts.append(True)

            broken = sessionmaker(bind=engine)()
            self.app.config.update(TESTING=False, DEBUG=False)
            try:
                with patch("components.decorators.db.db_session", broken):
                    missing = self.public.get("/not/a/real/route/404")
                    self.assertEqual(missing.status_code, 404)
                    self.assertEqual(attempts, [])
                    failed = self.public.get("/")
                    self.assertEqual(failed.status_code, 500)
                    self.assertEqual(len(attempts), 1)
                    for response in (missing, failed):
                        doc = BeautifulSoup(response.data, "html.parser")
                        self.assertEqual(doc.select(".sub_header__social a"), [])
                        self.assertNotIn(DEFAULT_TELEGRAM, response.get_data(as_text=True))
                        self.assertNotIn(DEFAULT_VK, response.get_data(as_text=True))
                        self.assertNotIn(directory, response.get_data(as_text=True))
                    self.assertIn("500", BeautifulSoup(failed.data, "html.parser").h1.get_text())
            finally:
                broken.close()
                engine.dispose()


    def test_failed_settings_query_is_not_hidden_by_default_links(self):
        self.db.close()
        SocialLinks.__table__.drop(self.engine)
        attempts = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def count_settings_reads(conn, cursor, statement, params, context, executemany):
            if "FROM social_links" in statement:
                attempts.append(True)

        self.app.config.update(TESTING=False, DEBUG=False)
        failed = self.public.get("/")
        self.assertEqual(failed.status_code, 500)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(BeautifulSoup(failed.data, "html.parser").select(".sub_header__social a"), [])
        self.assertNotIn(DEFAULT_TELEGRAM, failed.get_data(as_text=True))
        self.assertNotIn(DEFAULT_VK, failed.get_data(as_text=True))
