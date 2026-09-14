import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from components.models import (
    Article, ArticleProfile, HistoricalEntity, HistoricalEvent, ResearchSuggestion,
)
from database import Base
from services.research_extraction import (
    accept_event_suggestion,
    extract_research_suggestions,
    persist_article_suggestions,
)


ROOT = Path(__file__).resolve().parents[1]


class HistoricalEventExtractionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _article(self, content, kind="person", slug="event-article"):
        article = Article(title="Материал", content=content, slug=slug, status="published")
        article.profile = ArticleProfile(kind=kind)
        self.db.add(article)
        self.db.flush()
        return article

    def test_exact_birth_date_yields_event_and_profile_field(self):
        rows = extract_research_suggestions(
            "<p>Иван Петрович родился 12 марта 1871 года в Воронеже.</p>",
            profile_kind="person",
        )
        event = next(row for row in rows if row["suggestion_type"] == "event" and row["target_key"] == "birth")
        profile = next(row for row in rows if row["suggestion_type"] == "profile" and row["target_key"] == "birth_date")

        self.assertEqual(event["payload"]["start_year"], 1871)
        self.assertEqual(event["payload"]["start_month"], 3)
        self.assertEqual(event["payload"]["start_day"], 12)
        self.assertEqual(event["payload"]["date_qualifier"], "exact")
        self.assertEqual(profile["payload"]["value"], "1871-03-12")

    def test_year_only_birth_never_becomes_fake_january_first(self):
        rows = extract_research_suggestions(
            "<p>Он родился в 1871 году и позднее учился в семинарии.</p>",
            profile_kind="person",
        )
        birth = next(row for row in rows if row["suggestion_type"] == "event" and row["target_key"] == "birth")
        self.assertEqual(birth["payload"]["start_year"], 1871)
        self.assertIsNone(birth["payload"]["start_month"])
        self.assertIsNone(birth["payload"]["start_day"])
        self.assertFalse(any(row["target_key"] == "birth_date" for row in rows))

    def test_uncertain_and_interval_dates_keep_their_precision(self):
        circa = extract_research_suggestions(
            "Храм был основан около 1890 года.", profile_kind="temple"
        )
        founded = next(row for row in circa if row["suggestion_type"] == "event")
        self.assertEqual(founded["payload"]["date_qualifier"], "circa")
        self.assertEqual(founded["payload"]["start_year"], 1890)

        interval = extract_research_suggestions(
            "Священник служил здесь в 1909–1914 гг.", profile_kind="person"
        )
        service = next(row for row in interval if row["suggestion_type"] == "event")
        self.assertEqual(service["payload"]["date_qualifier"], "between")
        self.assertEqual(service["payload"]["start_year"], 1909)
        self.assertEqual(service["payload"]["end_year"], 1914)

    def test_temple_year_can_fill_legacy_profile_without_losing_event(self):
        rows = extract_research_suggestions(
            "Церковь построена в 1887 году.", profile_kind="temple"
        )
        self.assertTrue(any(row["suggestion_type"] == "event" and row["target_key"] == "founded" for row in rows))
        profile = next(row for row in rows if row["suggestion_type"] == "profile")
        self.assertEqual(profile["target_key"], "founded_year")
        self.assertEqual(profile["payload"]["value"], "1887")

    def test_persist_is_idempotent_and_old_text_becomes_stale(self):
        article = self._article("Родился 12 марта 1871 года.")
        persist_article_suggestions(self.db, article)
        self.db.commit()
        first_count = self.db.query(ResearchSuggestion).count()

        persist_article_suggestions(self.db, article)
        self.db.commit()
        self.assertEqual(self.db.query(ResearchSuggestion).count(), first_count)

        article.content = "Скончался 2 мая 1930 года."
        persist_article_suggestions(self.db, article)
        self.db.commit()
        statuses = [row.status for row in self.db.query(ResearchSuggestion).all()]
        self.assertIn("stale", statuses)
        self.assertIn("pending", statuses)

    def test_accept_event_links_primary_article_entity(self):
        article = self._article("Родился 12 марта 1871 года.", slug="accept-event")
        entity = HistoricalEntity(
            kind="person", canonical_name="Иван Петрович", slug="ivan-petrovich",
            primary_article_id=article.id,
        )
        self.db.add(entity)
        self.db.flush()
        article.profile.entity = entity
        rows = persist_article_suggestions(self.db, article)
        event_row = next(row for row in rows if row.suggestion_type == "event" and row.target_key == "birth")

        event = accept_event_suggestion(self.db, article, event_row, None)
        self.db.commit()

        self.assertIsInstance(event, HistoricalEvent)
        self.assertEqual(event.event_type, "birth")
        self.assertEqual(event.start_year, 1871)
        self.assertEqual(event.participants[0].entity_id, entity.id)
        self.assertEqual(event_row.status, "accepted")


class HistoricalEventExtractionStaticTests(unittest.TestCase):
    def test_migration_extends_source_citation_head(self):
        migration = (ROOT / "alembic/versions/e4f1a2b7c930_add_historical_events_and_suggestions.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "d9e4b7c2a510"', migration)
        self.assertIn('"historical_events"', migration)
        self.assertIn('"research_suggestions"', migration)
        self.assertIn('"event_citations"', migration)

    def test_editor_loads_reviewable_extractor_client(self):
        base = (ROOT / "templates/admin/^core/base.html").read_text(encoding="utf-8")
        client = (ROOT / "static/js/research-suggestions.js").read_text(encoding="utf-8")
        self.assertIn("research-suggestions-url", base)
        self.assertIn("research-suggestions.js", base)
        self.assertIn("Показать в тексте", client)
        self.assertIn("Подставить в поле", client)
        self.assertIn("Принять событие", client)


if __name__ == "__main__":
    unittest.main()
