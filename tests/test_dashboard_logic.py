import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask

from views.dashboard.categories.views import _build_choices, _would_create_cycle
from views.dashboard.settings import views as settings_views
from views.dashboard.settings.views import ReindexView
from views.dashboard.track.views import TrackView


class CategoryDashboardHelperTests(unittest.TestCase):
    def test_choices_are_hierarchical_and_can_exclude_current_category(self):
        rows = [
            SimpleNamespace(id=1, parent_id=None, name="Корень"),
            SimpleNamespace(id=2, parent_id=1, name="Дочерняя"),
            SimpleNamespace(id=3, parent_id=2, name="Внучатая"),
            SimpleNamespace(id=4, parent_id=None, name="Вторая"),
        ]
        choices = _build_choices(rows)
        self.assertEqual(
            choices,
            [
                ("", "Без родителя"),
                ("1", "Корень"),
                ("2", "─ Дочерняя"),
                ("3", "─ ─ Внучатая"),
                ("4", "Вторая"),
            ],
        )
        excluded = _build_choices(rows, excluded_id=2)
        self.assertNotIn(("2", "─ Дочерняя"), excluded)
        self.assertNotIn(("3", "─ ─ Внучатая"), excluded)

    def test_cycle_detection_handles_self_ancestor_missing_parent_and_existing_cycle(self):
        categories = {
            1: SimpleNamespace(id=1, parent_id=None),
            2: SimpleNamespace(id=2, parent_id=1),
            3: SimpleNamespace(id=3, parent_id=2),
        }
        session = MagicMock()
        session.get.side_effect = lambda model, category_id: categories.get(category_id)

        self.assertTrue(_would_create_cycle(session, category_id=1, parent_id=3))
        self.assertTrue(_would_create_cycle(session, category_id=2, parent_id=2))
        self.assertFalse(_would_create_cycle(session, category_id=3, parent_id=1))
        self.assertFalse(_would_create_cycle(session, category_id=3, parent_id=999))

        categories[1].parent_id = 2
        categories[2].parent_id = 1
        self.assertTrue(_would_create_cycle(session, category_id=99, parent_id=1))


class ReindexTaskTests(unittest.TestCase):
    def setUp(self):
        while settings_views.reindex_guard.locked():
            settings_views.reindex_guard.release()

    def tearDown(self):
        if settings_views.reindex_guard.locked():
            settings_views.reindex_guard.release()

    def _fake_session(self, articles):
        session = MagicMock()
        session.query.return_value.filter.return_value.all.return_value = articles
        return session

    def test_reindex_task_reports_success_and_closes_worker_session(self):
        articles = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        session = self._fake_session(articles)
        settings_views.reindex_progress = {
            "total": 0,
            "current": 0,
            "status": "running",
            "log": [],
        }
        settings_views.reindex_guard.acquire()

        with patch("views.dashboard.settings.views.SessionFactory", return_value=session), patch(
            "views.dashboard.settings.views.rebuild_index", return_value=2
        ) as rebuild:
            ReindexView().reindex_task()

        self.assertEqual(settings_views.reindex_progress["status"], "done")
        self.assertEqual(settings_views.reindex_progress["total"], 2)
        self.assertEqual(settings_views.reindex_progress["current"], 2)
        self.assertIn("Переиндексация завершена!", settings_views.reindex_progress["log"])
        rebuild.assert_called_once_with(session, settings_views.Article)
        session.close.assert_called_once()
        self.assertFalse(settings_views.reindex_guard.locked())

    def test_reindex_task_reports_error_and_always_releases_guard(self):
        session = self._fake_session([SimpleNamespace(id=1)])
        settings_views.reindex_progress = {
            "total": 0,
            "current": 0,
            "status": "running",
            "log": [],
        }
        settings_views.reindex_guard.acquire()

        with patch("views.dashboard.settings.views.SessionFactory", return_value=session), patch(
            "views.dashboard.settings.views.rebuild_index", side_effect=RuntimeError("index broken")
        ):
            ReindexView().reindex_task()

        self.assertEqual(settings_views.reindex_progress["status"], "error")
        self.assertTrue(any("index broken" in row for row in settings_views.reindex_progress["log"]))
        session.close.assert_called_once()
        self.assertFalse(settings_views.reindex_guard.locked())


class TrackViewTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SECRET_KEY="tests", PUBLIC_BASE_URL="https://example.test",
                               ANALYTICS_FIRST_PARTY_ENABLED=True)
        self.payload = {"article_id": 7, "duration": 42, "scroll_depth": 85,
                        "device_type": "mobile", "event_nonce": "a" * 32}
        self.headers = {"Content-Type": "application/json", "Origin": "https://example.test",
                        "Sec-Fetch-Site": "same-origin", "X-Analytics-Consent": "first-party-v1",
                        "X-Forwarded-For": "203.0.113.10, 10.0.0.1",
                        "User-Agent": "fixture raw UA", "Referer": "https://example.test/source",
                        "Cookie": "view_session_id=fixture-legacy-cookie"}

    def send(self, db, payload=None, headers=None, admitted=True):
        with self.app.test_request_context("/special/track-view", method="POST",
            data=json.dumps(self.payload if payload is None else payload),
            headers=self.headers if headers is None else headers,
            base_url="https://example.test"), patch("views.dashboard.track.views.admit", return_value=admitted) as admission:
            response = TrackView.post.__wrapped__(TrackView(), db_session=db)
        return response, admission

    def test_tracking_stores_only_non_identifying_article_statistics(self):
        db = MagicMock()
        db.scalar.return_value = 7
        response, admission = self.send(db)
        self.assertEqual(response.status_code, 204)
        admission.assert_called_once_with(7, "a" * 32)
        db.add.assert_called_once()
        view = db.add.call_args.args[0]
        self.assertEqual((view.article_id, view.duration_seconds, view.scroll_depth, view.device_type),
                         (7, 42, 85, "mobile"))
        for field in ("ip_address", "user_agent", "referrer", "session_id", "country", "city", "browser", "os"):
            self.assertIsNone(getattr(view, field), field)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", response.headers)
        db.commit.assert_called_once()

    def test_disabled_missing_consent_cross_origin_and_privacy_signals(self):
        db = MagicMock()
        self.app.config["ANALYTICS_FIRST_PARTY_ENABLED"] = False
        response, admission = self.send(db)
        self.assertEqual(response.status_code, 204)
        admission.assert_not_called()
        self.app.config["ANALYTICS_FIRST_PARTY_ENABLED"] = True
        for changes in ({"X-Analytics-Consent": ""}, {"Origin": "https://other.test"},
                        {"Sec-Fetch-Site": "cross-site"}, {"DNT": "1"}, {"Sec-GPC": "1"}):
            response, admission = self.send(db, headers={**self.headers, **changes})
            self.assertEqual(response.status_code, 403, changes)
            admission.assert_not_called()
        db.scalar.assert_not_called()
        db.add.assert_not_called()

    def test_invalid_payloads_and_no_admission_do_not_touch_database(self):
        db = MagicMock()
        for changes in ({"article_id": True}, {"duration": 1801}, {"scroll_depth": -1},
                        {"device_type": "bot"}, {"event_nonce": "not-random-id"},
                        {"ip_address": "203.0.113.10"}):
            response, admission = self.send(db, {**self.payload, **changes})
            self.assertEqual(response.status_code, 400, changes)
            admission.assert_not_called()
        for raw, status in (("x" * 513, 413), ('{"article_id":7,"article_id":8}', 400), ("{", 400)):
            with self.app.test_request_context("/special/track-view", method="POST",
                data=raw, headers=self.headers, base_url="https://example.test"), patch("views.dashboard.track.views.admit") as admission:
                response = TrackView.post.__wrapped__(TrackView(), db_session=db)
            self.assertEqual(status, response.status_code)
            admission.assert_not_called()
        response, admission = self.send(db, admitted=False)
        self.assertEqual(response.status_code, 204)
        admission.assert_called_once()
        db.scalar.assert_not_called()
        db.add.assert_not_called()

    def test_unknown_or_unpublished_article_and_commit_failure(self):
        db = MagicMock()
        db.scalar.return_value = None
        response, _ = self.send(db)
        self.assertEqual(response.status_code, 404)
        db.add.assert_not_called()
        db.commit.assert_not_called()
        db.scalar.return_value = 7
        db.commit.side_effect = RuntimeError("synthetic busy")
        with self.assertLogs("views.dashboard.track.views", "WARNING") as logs:
            response, _ = self.send(db)
        self.assertEqual(response.status_code, 204)
        self.assertNotIn("synthetic busy", str(logs.output))


if __name__ == "__main__":
    unittest.main()
