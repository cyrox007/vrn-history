import unittest
from unittest.mock import patch, MagicMock
from setting import config
from urllib.parse import urlencode

import test_admin_runtime_routes as admin_routes
from components.models import (
    ArticleProfile, HistoricalEntity, HistoricalEvent, ResearchSuggestion,
)


class HistoricalEventSuggestionRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_routes.AdminRuntimeRouteTests.setUpClass()

    def setUp(self):
        self.fixture = admin_routes.AdminRuntimeRouteTests(
            methodName="test_dashboard_and_major_admin_lists_render_with_sqlite_data"
        )
        self.fixture.setUp()
        self.article = self.fixture._fresh(
            admin_routes.Article, self.fixture.article_id
        )
        self.article.content = (
            "<p>Иван Петрович родился 12 марта 1871 года в Воронеже. "
            "Скончался 2 мая 1930 года.</p>"
        )
        self.entity = HistoricalEntity(
            kind="person",
            canonical_name="Иван Петрович",
            slug="ivan-petrovich-suggestions",
            primary_article=self.article,
        )
        self.article.profile = ArticleProfile(kind="person", entity=self.entity)
        self.fixture.db.add(self.entity)
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def _suggestions_url(self, **query):
        url = self.fixture._url("admin.article_research_suggestions")
        if query:
            url = f"{url}?{urlencode(query)}"
        return url

    def _refresh_url(self, article_id=None):
        return self.fixture._url(
            "admin.article_research_suggestions_refresh",
            article_id=article_id or self.fixture.article_id,
        )

    def _refresh(self):
        return self.fixture.client.post(self._refresh_url())

    def test_live_analysis_returns_candidates_without_writing_database(self):
        response = self.fixture.client.post(
            self._suggestions_url(),
            json={
                "content": "<p>Священник родился в 1871 году.</p>",
                "profile_kind": "person",
            },
        )
        self.assertEqual(response.status_code, 200, response.data[:500])
        data = response.get_json()
        birth = next(
            row for row in data["suggestions"]
            if row["suggestion_type"] == "event" and row["target_key"] == "birth"
        )
        self.assertEqual(birth["payload"]["start_year"], 1871)
        self.assertIsNone(birth["payload"]["start_month"])
        self.assertEqual(
            self.fixture.db.query(ResearchSuggestion).count(), 0,
            "live analysis must stay ephemeral",
        )
        self.assertEqual(
            self.fixture.db.query(HistoricalEvent).count(), 0,
            "recognition alone must never create canonical historical facts",
        )

    def test_get_is_read_only_and_post_refresh_is_idempotent(self):
        read_url = self._suggestions_url(article_id=self.fixture.article_id)
        empty = self.fixture.client.get(read_url)
        self.assertEqual(empty.status_code, 200, empty.data[:500])
        self.assertEqual(empty.get_json()["suggestions"], [])
        self.assertEqual(self.fixture.db.query(ResearchSuggestion).count(), 0)

        first = self._refresh()
        self.assertEqual(first.status_code, 200, first.data[:500])
        first_rows = first.get_json()["suggestions"]
        self.assertTrue(any(row["target_key"] == "birth" for row in first_rows))
        self.assertTrue(any(row["target_key"] == "death" for row in first_rows))
        count = self.fixture.db.query(ResearchSuggestion).count()
        self.assertGreaterEqual(count, 4)  # two events + two exact legacy-profile proposals

        second = self._refresh()
        self.assertEqual(second.status_code, 200, second.data[:500])
        self.assertEqual(self.fixture.db.query(ResearchSuggestion).count(), count)
        self.assertEqual(
            {row["fingerprint"] for row in second.get_json()["suggestions"]},
            {row["fingerprint"] for row in first_rows},
        )

        listed = self.fixture.client.get(read_url)
        self.assertEqual(listed.status_code, 200, listed.data[:500])
        self.assertEqual(
            {row["fingerprint"] for row in listed.get_json()["suggestions"]},
            {row["fingerprint"] for row in first_rows},
        )

    def test_reject_keeps_decision_and_does_not_create_event(self):
        refresh = self._refresh()
        event = next(
            row for row in refresh.get_json()["suggestions"]
            if row["suggestion_type"] == "event" and row["target_key"] == "birth"
        )
        review_url = self.fixture._url(
            "admin.article_research_suggestion_review",
            suggestion_id=event["id"],
        )
        response = self.fixture.client.post(review_url, json={"action": "reject"})
        self.assertEqual(response.status_code, 200, response.data[:500])
        stored = self.fixture._fresh(ResearchSuggestion, event["id"])
        self.assertEqual(stored.status, "rejected")
        self.assertEqual(stored.reviewed_by, self.fixture.admin_id)
        self.assertEqual(self.fixture.db.query(HistoricalEvent).count(), 0)

        # Explicit rejection is durable: re-analysis must not silently return it to review.
        repeated = self._refresh()
        fingerprints = {row["fingerprint"] for row in repeated.get_json()["suggestions"]}
        self.assertNotIn(event["fingerprint"], fingerprints)
        self.assertEqual(self.fixture._fresh(ResearchSuggestion, event["id"]).status, "rejected")

    def test_accept_event_is_explicit_and_links_article_entity(self):
        refresh = self._refresh()
        event = next(
            row for row in refresh.get_json()["suggestions"]
            if row["suggestion_type"] == "event" and row["target_key"] == "birth"
        )
        review_url = self.fixture._url(
            "admin.article_research_suggestion_review",
            suggestion_id=event["id"],
        )
        base = self.fixture.app.config["PUBLIC_BASE_URL"]
        expected_urls = {base + self.fixture._url("public.person_detail", entity_slug=self.entity.slug)}
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            accepted = self.fixture.client.post(review_url, json={"action": "accept_event"})
            self.assertEqual(accepted.status_code, 200, accepted.data[:500])
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), expected_urls)
        self.assertEqual(accepted.status_code, 200, accepted.data[:500])
        event_id = accepted.get_json()["event_id"]

        historical_event = self.fixture._fresh(HistoricalEvent, event_id)
        self.assertEqual(historical_event.event_type, "birth")
        self.assertEqual(historical_event.start_year, 1871)
        self.assertEqual(historical_event.start_month, 3)
        self.assertEqual(historical_event.start_day, 12)
        self.assertEqual(historical_event.origin_article_id, self.fixture.article_id)
        self.assertEqual(historical_event.participants[0].entity_id, self.entity.id)
        self.assertEqual(
            self.fixture._fresh(ResearchSuggestion, event["id"]).status,
            "accepted",
        )

    def test_missing_article_and_bad_review_action_are_safe(self):
        missing = self.fixture.client.post(self._refresh_url(article_id=999999))
        self.assertEqual(missing.status_code, 404)

        refresh = self._refresh()
        row = refresh.get_json()["suggestions"][0]
        review_url = self.fixture._url(
            "admin.article_research_suggestion_review",
            suggestion_id=row["id"],
        )
        invalid = self.fixture.client.post(review_url, json={"action": "unknown"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            self.fixture._fresh(ResearchSuggestion, row["id"]).status,
            "pending",
        )


if __name__ == "__main__":
    unittest.main()
