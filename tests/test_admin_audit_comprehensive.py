import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import UserActivity
from database import Base
from services.admin_audit import activity_period_utc, list_activity
from services.admin_audit_hooks import _event_for_request, _is_admin_mutation
from setting import config


ROOT = Path(__file__).resolve().parents[1]


class AdminAuditPeriodTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_moscow_calendar_day_is_converted_to_utc_boundaries(self):
        start, end = activity_period_utc("2026-09-14", "2026-09-14")
        self.assertEqual(start, datetime(2026, 9, 13, 21, 0, 0))
        self.assertEqual(end, datetime(2026, 9, 14, 21, 0, 0))

    def test_list_activity_filters_the_whole_selected_local_period(self):
        self.db.add_all([
            UserActivity(
                username="system",
                action="before",
                created_at=datetime(2026, 9, 13, 20, 59, 59),
                changes={},
            ),
            UserActivity(
                username="editor",
                action="inside.start",
                created_at=datetime(2026, 9, 13, 21, 0, 0),
                changes={},
            ),
            UserActivity(
                username="editor",
                action="inside.end",
                created_at=datetime(2026, 9, 14, 20, 59, 59),
                changes={},
            ),
            UserActivity(
                username="system",
                action="after",
                created_at=datetime(2026, 9, 14, 21, 0, 0),
                changes={},
            ),
        ])
        self.db.commit()

        rows, total, _, _ = list_activity(
            self.db,
            date_from="2026-09-14",
            date_to="2026-09-14",
        )
        self.assertEqual(total, 2)
        self.assertEqual({row.action for row in rows}, {"inside.start", "inside.end"})


class AdminAuditHookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def test_future_admin_mutation_has_generic_audit_fallback(self):
        with self.app.test_request_context(
            f"{config.ADMIN_ROUTE_PREFIX}/future-function",
            method="POST",
        ):
            self.assertTrue(_is_admin_mutation("admin.future_function"))
            action, entity_type, id_arg, description = _event_for_request("admin.future_function")
        self.assertEqual(action, "admin.mutation")
        self.assertEqual(entity_type, "admin")
        self.assertIsNone(id_arg)
        self.assertIn("admin.future_function", description)

    def test_noisy_technical_requests_stay_out_of_persistent_journal(self):
        with self.app.test_request_context(
            f"{config.ADMIN_ROUTE_PREFIX}/article/autosave",
            method="POST",
        ):
            self.assertFalse(_is_admin_mutation("admin.article_autosave"))
        with self.app.test_request_context(
            f"{config.ADMIN_ROUTE_PREFIX}/settings/live-state",
            method="DELETE",
        ):
            self.assertFalse(_is_admin_mutation("admin.live_state"))

    def test_research_review_gets_specific_action(self):
        with self.app.test_request_context(
            f"{config.ADMIN_ROUTE_PREFIX}/article/research-suggestions/123",
            method="POST",
            json={"action": "accept_event"},
        ):
            event = _event_for_request("admin.article_research_suggestion_review")
        self.assertEqual(event[0], "research.suggestion.accept_event")
        self.assertEqual(event[1], "research_suggestion")

    def test_relation_review_gets_specific_action(self):
        with self.app.test_request_context(
            f"{config.ADMIN_ROUTE_PREFIX}/article/research-suggestions/123",
            method="POST",
            json={"action": "accept_relation"},
        ):
            event = _event_for_request("admin.article_research_suggestion_review")
        self.assertEqual(event[0], "research.suggestion.accept_relation")
        self.assertEqual(event[1], "research_suggestion")
        self.assertIn("исторической связи", event[3])


class AdminAuditTemplateTests(unittest.TestCase):
    def test_activity_screen_has_period_filters_and_marks_db_time_as_utc(self):
        template = (ROOT / "templates/admin/settings/activity.html").read_text(encoding="utf-8")
        self.assertIn('name="date_from"', template)
        self.assertIn('name="date_to"', template)
        self.assertIn("isoformat() ~ 'Z'", template)
        self.assertIn("часовому поясу браузера", template)
        self.assertIn("research.suggestion.accept_event", template)
        self.assertIn("research.suggestion.accept_relation", template)
        self.assertIn("system.recommendations.retrain", template)

    def test_audit_hook_covers_main_mutating_admin_surfaces(self):
        source = (ROOT / "services/admin_audit_hooks.py").read_text(encoding="utf-8")
        for endpoint in (
            "admin.articles_create",
            "admin.articles_edit",
            "admin.articles_delete",
            "admin.categories_create",
            "admin.categories_edit",
            "admin.categories_delete",
            "admin.user_edit",
            "admin.user_change_password",
            "admin.user_delete",
            "admin.reindex",
            "admin.article_revision_restore",
            "admin.article_research_suggestions_refresh",
            "admin.article_research_suggestion_review",
        ):
            self.assertIn(endpoint, source)
        self.assertIn("research.suggestion.accept_relation", source)
        self.assertIn("admin.mutation", source)


if __name__ == "__main__":
    unittest.main()
