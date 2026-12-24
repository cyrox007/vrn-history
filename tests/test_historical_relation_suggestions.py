import unittest
from unittest.mock import patch, MagicMock
from setting import config

import test_admin_runtime_routes as admin_routes
from components.models import (
    Article, ArticleProfile, HistoricalEntity, HistoricalRelation,
    HistoricalRelationEvidence, ResearchSuggestion,
)


class HistoricalRelationSuggestionRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_routes.AdminRuntimeRouteTests.setUpClass()

    def setUp(self):
        self.fixture = admin_routes.AdminRuntimeRouteTests(
            methodName="test_dashboard_and_major_admin_lists_render_with_sqlite_data"
        )
        self.fixture.setUp()
        self.article = self.fixture._fresh(Article, self.fixture.article_id)
        self.article.content = "<p>В 1901 году служил в Казанском храме.</p>"
        self.person = HistoricalEntity(
            kind="person",
            canonical_name="Иоанн Петров",
            slug="ioann-petrov-relations",
            primary_article=self.article,
        )
        self.article.profile = ArticleProfile(kind="person", entity=self.person)

        self.church_article = Article(
            title="Казанский храм",
            slug="kazanskiy-khram-relations",
            content="<p>История храма.</p>",
            status="published",
        )
        self.fixture.db.add(self.church_article)
        self.fixture.db.flush()
        self.church = HistoricalEntity(
            kind="church",
            canonical_name="Казанский храм",
            slug="kazanskiy-khram-entity-relations",
            primary_article=self.church_article,
        )
        self.church_article.profile = ArticleProfile(kind="temple", entity=self.church)
        self.fixture.db.add_all([self.person, self.church])
        self.fixture.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def _suggestions_url(self):
        return self.fixture._url("admin.article_research_suggestions")

    def _refresh_url(self):
        return self.fixture._url(
            "admin.article_research_suggestions_refresh",
            article_id=self.article.id,
        )

    def test_live_relation_analysis_is_ephemeral_and_points_to_known_entity(self):
        response = self.fixture.client.post(
            self._suggestions_url(),
            json={
                "article_id": self.article.id,
                "content": "<p>В 1902 году служил в Казанском храме.</p>",
                "profile_kind": "person",
            },
        )
        self.assertEqual(response.status_code, 200, response.data[:500])
        relation = next(
            row for row in response.get_json()["suggestions"]
            if row["suggestion_type"] == "relation"
        )
        self.assertEqual(relation["target_key"], "served_at")
        self.assertEqual(relation["payload"]["target_entity_id"], self.church.id)
        self.assertEqual(relation["payload"]["target_name"], "Казанский храм")
        self.assertEqual(self.fixture.db.query(HistoricalRelation).count(), 0)

    def test_refresh_persists_relation_proposal_and_accept_creates_evidence(self):
        refresh = self.fixture.client.post(self._refresh_url())
        self.assertEqual(refresh.status_code, 200, refresh.data[:500])
        relation = next(
            row for row in refresh.get_json()["suggestions"]
            if row["suggestion_type"] == "relation"
        )
        self.assertIn("служил в Казанском храме", relation["evidence_text"])

        review_url = self.fixture._url(
            "admin.article_research_suggestion_review",
            suggestion_id=relation["id"],
        )
        base = self.fixture.app.config["PUBLIC_BASE_URL"]
        expected_urls = {base + self.fixture._url("public.person_detail", entity_slug=self.person.slug),
                        base + self.fixture._url("public.church_detail", entity_slug=self.church.slug),
                        base + self.fixture._url("public.article_detail_with_category", category_slug="churches", article_slug=self.article.slug)}
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            accepted = self.fixture.client.post(review_url, json={"action": "accept_relation"})
            self.assertEqual(accepted.status_code, 200, accepted.data[:500])
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), expected_urls)
        self.assertEqual(accepted.status_code, 200, accepted.data[:500])

        graph = self.fixture.db.get(HistoricalRelation, accepted.get_json()["relation_id"])
        self.fixture.db.refresh(graph)
        self.assertEqual(graph.source_entity_id, self.person.id)
        self.assertEqual(graph.target_entity_id, self.church.id)
        self.assertEqual(graph.relation_type, "served_at")
        proof = self.fixture.db.query(HistoricalRelationEvidence).filter_by(
            relation_id=graph.id,
            origin_article_id=self.article.id,
        ).one()
        self.assertIn("служил в Казанском храме", proof.evidence_text)
        self.assertEqual(
            self.fixture._fresh(ResearchSuggestion, relation["id"]).status,
            "accepted",
        )
        self.assertTrue(any(
            item.related_article_id == self.church_article.id
            and item.relation_type == "served_at"
            for item in self.fixture._fresh(Article, self.article.id).outgoing_relations
        ))

    def test_plain_mention_without_relation_marker_is_not_suggested(self):
        response = self.fixture.client.post(
            self._suggestions_url(),
            json={
                "article_id": self.article.id,
                "content": "<p>В документах также упоминается Казанский храм.</p>",
                "profile_kind": "person",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(
            row["suggestion_type"] == "relation"
            for row in response.get_json()["suggestions"]
        ))


if __name__ == "__main__":
    unittest.main()
