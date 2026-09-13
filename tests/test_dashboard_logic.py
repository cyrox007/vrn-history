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
        self.app.config["SECRET_KEY"] = "tests"

    @staticmethod
    def _session(article_exists=True):
        session = MagicMock()
        session.query.return_value.filter_by.return_value.first.return_value = (
            SimpleNamespace(id=7) if article_exists else None
        )
        return session

    def test_tracking_creates_view_with_device_geo_and_forwarded_ip(self):
        session = self._session()
        geo = SimpleNamespace(
            country=SimpleNamespace(name="Germany"), city=SimpleNamespace(name="Berlin")
        )
        payload = {"article_id": 7, "duration": 42, "scroll_depth": 85}
        headers = {
            "Content-Type": "application/json",
            "X-Forwarded-For": "203.0.113.10, 10.0.0.1",
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile",
            "Referer": "https://example.test/source",
            "Cookie": "view_session_id=session-123",
        }
        with self.app.test_request_context(
            "/special/track-view",
            method="POST",
            data=json.dumps(payload),
            headers=headers,
        ), patch("views.dashboard.track.views.reader.city", return_value=geo):
            response = TrackView.post.__wrapped__(TrackView(), db_session=session)

        self.assertEqual(response.status_code, 204)
        session.add.assert_called_once()
        view = session.add.call_args.args[0]
        self.assertEqual(view.article_id, 7)
        self.assertEqual(view.ip_address, "203.0.113.10")
        self.assertEqual(view.duration_seconds, 42)
        self.assertEqual(view.scroll_depth, 85)
        self.assertEqual(view.country, "Germany")
        self.assertEqual(view.city, "Berlin")
        self.assertEqual(view.session_id, "session-123")
        self.assertEqual(view.device_type, "mobile")
        session.commit.assert_called_once()

    def test_tracking_unknown_geo_falls_back_and_generates_session_id(self):
        session = self._session()
        with self.app.test_request_context(
            "/special/track-view",
            method="POST",
            data=json.dumps({"article_id": 7}),
            content_type="application/json",
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        ), patch("views.dashboard.track.views.reader.city", side_effect=RuntimeError("geo")):
            response = TrackView.post.__wrapped__(TrackView(), db_session=session)

        self.assertEqual(response.status_code, 204)
        view = session.add.call_args.args[0]
        self.assertEqual(view.country, "Unknown")
        self.assertEqual(view.city, "Unknown")
        self.assertTrue(view.session_id)
        self.assertEqual(view.device_type, "desktop")

    def test_tracking_returns_404_for_unknown_article(self):
        session = self._session(article_exists=False)
        with self.app.test_request_context(
            "/special/track-view",
            method="POST",
            data=json.dumps({"article_id": 999}),
            content_type="application/json",
        ), patch("views.dashboard.track.views.reader.city", side_effect=RuntimeError("geo")):
            response = TrackView.post.__wrapped__(TrackView(), db_session=session)

        self.assertEqual(response.status_code, 404)
        session.add.assert_not_called()
        session.commit.assert_not_called()

    def test_tracking_commit_failure_does_not_break_beacon_response(self):
        session = self._session()
        session.commit.side_effect = RuntimeError("database busy")
        with self.app.test_request_context(
            "/special/track-view",
            method="POST",
            data=json.dumps({"article_id": 7}),
            content_type="application/json",
        ), patch("views.dashboard.track.views.reader.city", side_effect=RuntimeError("geo")):
            response = TrackView.post.__wrapped__(TrackView(), db_session=session)
        self.assertEqual(response.status_code, 204)


if __name__ == "__main__":
    unittest.main()
