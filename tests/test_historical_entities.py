import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from components.models import Article, HistoricalEntity
from database import Base
from services.historical_entities import get_public_entity
from services.research_data import sync_article_research


ROOT = Path(__file__).resolve().parents[1]


def research_payload(kind):
    return {
        "profile": {
            "kind": kind,
            "alternate_names": None,
            "birth_date": None,
            "death_date": None,
            "church_rank": None,
            "secular_name": None,
            "location": None,
            "founded_year": None,
            "closed_year": None,
            "current_state": None,
        },
        "sources": [],
        "relations": [],
    }


class HistoricalEntityRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _article(self, title="Иоанн Петров", slug="ioann-petrov", status="published"):
        article = Article(
            title=title,
            content="<p>Исторический текст</p>",
            slug=slug,
            status=status,
        )
        self.db.add(article)
        self.db.flush()
        return article

    def test_person_passport_gets_one_stable_entity(self):
        article = self._article()
        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()

        entity_id = article.profile.entity_id
        entity = self.db.get(HistoricalEntity, entity_id)
        self.assertIsNotNone(entity)
        self.assertEqual(entity.kind, "person")
        self.assertEqual(entity.canonical_name, "Иоанн Петров")
        self.assertEqual(entity.slug, "ioann-petrov")
        self.assertEqual(entity.primary_article_id, article.id)

        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()
        self.assertEqual(article.profile.entity_id, entity_id)
        self.assertEqual(self.db.query(HistoricalEntity).count(), 1)

    def test_temple_maps_to_church_entity(self):
        article = self._article("Казанский храм", "kazanskiy-khram")
        sync_article_research(self.db, article, research_payload("temple"))
        self.db.commit()
        self.assertEqual(article.profile.entity.kind, "church")

    def test_kind_switch_preserves_and_reuses_original_identity(self):
        article = self._article()
        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()
        person_id = article.profile.entity_id

        sync_article_research(self.db, article, research_payload("article"))
        self.db.commit()
        self.assertIsNone(article.profile.entity_id)
        self.assertEqual(self.db.get(HistoricalEntity, person_id).primary_article_id, article.id)

        sync_article_research(self.db, article, research_payload("temple"))
        self.db.commit()
        church_id = article.profile.entity_id
        self.assertNotEqual(church_id, person_id)
        self.assertEqual(article.profile.entity.kind, "church")

        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()
        self.assertEqual(article.profile.entity_id, person_id)
        self.assertEqual(self.db.query(HistoricalEntity).count(), 2)

    def test_entity_slug_does_not_follow_article_slug_changes(self):
        article = self._article()
        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()
        entity = article.profile.entity
        original_slug = entity.slug

        article.slug = "new-publication-slug"
        article.title = "Иоанн Петров — уточнённое имя"
        sync_article_research(self.db, article, research_payload("person"))
        self.db.commit()

        self.assertEqual(entity.slug, original_slug)
        self.assertEqual(entity.canonical_name, article.title)

    def test_public_entity_hides_draft_only_identity_and_lists_published_articles(self):
        published = self._article("Иоанн Петров", "ioann-public")
        sync_article_research(self.db, published, research_payload("person"))
        entity = published.profile.entity

        second = self._article("Второй материал", "ioann-second", status="published")
        sync_article_research(self.db, second, research_payload("person"))
        second.profile.entity = entity

        draft = self._article("Черновик", "ioann-draft", status="draft")
        sync_article_research(self.db, draft, research_payload("person"))
        draft.profile.entity = entity
        self.db.commit()

        bundle = get_public_entity(self.db, "person", entity.slug)
        self.assertIsNotNone(bundle)
        self.assertEqual(bundle.primary_profile.article_id, published.id)
        self.assertEqual([item.id for item in bundle.articles], [published.id, second.id])

        hidden = draft.profile.entity
        draft.profile.entity = hidden
        published.profile.entity = None
        second.profile.entity = None
        self.db.commit()
        self.assertIsNone(get_public_entity(self.db, "person", entity.slug))


class HistoricalEntityStaticTests(unittest.TestCase):
    def test_migration_extends_revision_head_and_backfills_passports(self):
        migration = (ROOT / "alembic/versions/c8d3f2a1b640_add_historical_entities.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "b7c2e91d4f30"', migration)
        self.assertIn('"historical_entities"', migration)
        self.assertIn('"entity_id"', migration)
        self.assertIn("p.kind IN ('person', 'temple')", migration)
        self.assertIn("uq_historical_entities_primary_article_kind", migration)

    def test_public_routes_have_stable_kind_specific_urls(self):
        router = (ROOT / "views/public/entities/router.py").read_text(encoding="utf-8")
        self.assertIn('"/people/<entity_slug>"', router)
        self.assertIn('"/churches/<entity_slug>"', router)
        self.assertIn('"/places/<entity_slug>"', router)
        self.assertIn('"public.person_detail"', router)

    def test_article_research_links_to_entity_card(self):
        template = (ROOT / "templates/public/articles/research.html").read_text(encoding="utf-8")
        self.assertIn("profile.entity", template)
        self.assertIn("public.person_detail", template)
        self.assertIn("Открыть карточку", template)


if __name__ == "__main__":
    unittest.main()
