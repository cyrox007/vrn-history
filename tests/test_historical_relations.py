import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from components.models import Article, ArticleRelation, HistoricalRelation, HistoricalRelationEvidence
from database import Base
from services.historical_relation_hooks import install_historical_relation_hooks
from services.historical_relations import (
    add_relation_evidence,
    backfill_historical_relations,
    public_entity_relations,
    sync_article_entity_relations,
)
from services.research_data import sync_article_research


ROOT = Path(__file__).resolve().parents[1]


def payload(kind, relations=None):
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
        "relations": list(relations or []),
    }


class HistoricalRelationRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def article(self, title, slug, kind, status="published"):
        article = Article(title=title, slug=slug, content="<p>Текст</p>", status=status)
        self.db.add(article)
        self.db.flush()
        sync_article_research(self.db, article, payload(kind))
        self.db.flush()
        return article

    def test_legacy_article_relation_projects_to_one_canonical_edge(self):
        person = self.article("Иоанн Петров", "ioann-petrov", "person")
        church = self.article("Казанский храм", "kazanskiy-khram", "temple")
        person.outgoing_relations.append(ArticleRelation(
            related_article_id=church.id,
            relation_type="served_at",
            note="Настоятель в 1901 году",
        ))
        self.db.flush()

        count = sync_article_entity_relations(self.db, person)
        self.db.commit()

        self.assertEqual(count, 1)
        relation = self.db.query(HistoricalRelation).one()
        self.assertEqual(relation.source_entity_id, person.profile.entity_id)
        self.assertEqual(relation.target_entity_id, church.profile.entity_id)
        self.assertEqual(relation.relation_type, "served_at")
        self.assertEqual(len(relation.evidence), 1)
        self.assertEqual(relation.evidence[0].origin_article_id, person.id)
        self.assertEqual(relation.evidence[0].note, "Настоятель в 1901 году")

        sync_article_entity_relations(self.db, person)
        self.db.commit()
        self.assertEqual(self.db.query(HistoricalRelation).count(), 1)
        self.assertEqual(self.db.query(HistoricalRelationEvidence).count(), 1)

    def test_multiple_publications_can_support_same_edge(self):
        person = self.article("Иоанн Петров", "ioann-petrov", "person")
        church = self.article("Казанский храм", "kazanskiy-khram", "temple")
        second = self.article("Послужной список Иоанна Петрова", "ioann-service", "person")
        second.profile.entity = person.profile.entity
        self.db.flush()

        add_relation_evidence(
            self.db,
            source_entity_id=person.profile.entity_id,
            target_entity_id=church.profile.entity_id,
            relation_type="served_at",
            origin_article_id=person.id,
            evidence_text="Служил в Казанском храме.",
        )
        add_relation_evidence(
            self.db,
            source_entity_id=person.profile.entity_id,
            target_entity_id=church.profile.entity_id,
            relation_type="served_at",
            origin_article_id=second.id,
            evidence_text="Назначен настоятелем Казанского храма.",
        )
        self.db.commit()

        self.assertEqual(self.db.query(HistoricalRelation).count(), 1)
        relation = self.db.query(HistoricalRelation).one()
        self.assertEqual(len(relation.evidence), 2)

    def test_public_graph_hides_target_without_published_material(self):
        person = self.article("Иоанн Петров", "ioann-petrov", "person")
        public_church = self.article("Казанский храм", "kazanskiy-khram", "temple")
        draft_church = self.article("Черновой храм", "draft-church", "temple", status="draft")

        add_relation_evidence(
            self.db,
            source_entity_id=person.profile.entity_id,
            target_entity_id=public_church.profile.entity_id,
            relation_type="served_at",
            origin_article_id=person.id,
        )
        add_relation_evidence(
            self.db,
            source_entity_id=person.profile.entity_id,
            target_entity_id=draft_church.profile.entity_id,
            relation_type="associated_with",
            origin_article_id=person.id,
        )
        self.db.commit()

        rows = public_entity_relations(self.db, person.profile.entity_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].other_entity.id, public_church.profile.entity_id)
        self.assertEqual(rows[0].label, "Служил в")

        incoming = public_entity_relations(self.db, public_church.profile.entity_id)
        self.assertEqual(len(incoming), 1)
        self.assertEqual(incoming[0].other_entity.id, person.profile.entity_id)
        self.assertEqual(incoming[0].label, "Здесь служил")

    def test_backfill_is_idempotent(self):
        person = self.article("Иоанн Петров", "ioann-petrov", "person")
        church = self.article("Казанский храм", "kazanskiy-khram", "temple")
        person.outgoing_relations.append(ArticleRelation(
            related_article_id=church.id,
            relation_type="served_at",
        ))
        self.db.commit()

        first = backfill_historical_relations(self.db)
        self.db.commit()
        second = backfill_historical_relations(self.db)
        self.db.commit()

        self.assertEqual(first[0], 2)
        self.assertEqual(second[0], 2)
        self.assertEqual(self.db.query(HistoricalRelation).count(), 1)
        self.assertEqual(self.db.query(HistoricalRelationEvidence).count(), 1)

    def test_commit_hook_tracks_normal_article_save_and_removal(self):
        install_historical_relation_hooks()
        person = self.article("Иоанн Петров", "ioann-petrov", "person")
        church = self.article("Казанский храм", "kazanskiy-khram", "temple")
        self.db.commit()

        sync_article_research(self.db, person, payload("person", [{
            "related_article_id": church.id,
            "relation_type": "served_at",
            "note": "Настоятель",
        }]))
        self.db.commit()

        relation = self.db.query(HistoricalRelation).one()
        self.assertEqual(relation.relation_type, "served_at")
        self.assertEqual(relation.evidence[0].origin_article_id, person.id)

        sync_article_research(self.db, person, payload("person"))
        self.db.commit()
        self.assertEqual(self.db.query(HistoricalRelation).count(), 0)
        self.assertEqual(self.db.query(HistoricalRelationEvidence).count(), 0)


class HistoricalRelationStaticTests(unittest.TestCase):
    def test_migration_extends_event_head(self):
        migration = (ROOT / "alembic/versions/f5b2c3d4e610_add_historical_relations.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "e4f1a2b7c930"', migration)
        self.assertIn('"historical_relations"', migration)
        self.assertIn('"historical_relation_evidence"', migration)
        self.assertIn("uq_historical_relations_direction_type", migration)

    def test_public_entity_route_loads_graph_relations(self):
        view = (ROOT / "views/public/entities/views.py").read_text(encoding="utf-8")
        self.assertIn("public_entity_relations", view)
        self.assertIn("relations=public_entity_relations", view)

    def test_app_installs_atomic_relation_sync_hook(self):
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("install_historical_relation_hooks", app_source)
        hook_source = (ROOT / "services/historical_relation_hooks.py").read_text(encoding="utf-8")
        self.assertIn('event.listen(Session, "before_commit"', hook_source)
        self.assertIn("session.flush()", hook_source)


if __name__ == "__main__":
    unittest.main()
