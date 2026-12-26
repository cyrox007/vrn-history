"""A14 real PostgreSQL: bounded temporal selection after public visibility."""
import os
import unittest
from uuid import uuid4
from sqlalchemy import event
from database import SessionFactory
from setting import config
from components.models import Article, ArticleCitation, HistoricalEvent, HistoricalEventParticipant
from services.historical_entities import public_entity_timeline, TimelineLimit
from services.genealogy import public_person, public_genealogy
from services.historical_editor import command
from services.historical_assertions import add_evidence, review_assertion
from test_genealogy_postgres import seed_genealogy
from test_a14_cards import add_event

def seed_card(db):
    suffix=uuid4().hex[:8]
    ids=seed_genealogy(db,suffix)
    state=command(db,ids["actor"],ids["root_article"],{"operation":"genealogy","entity_id":ids["root"],
        "target_id":ids["target"],"relation_type":"father_of","direction":"incoming"})
    claim=next(a for g in state["groups"] for a in g["assertions"] if a["status"]=="unreviewed")
    proof=add_evidence(db,ids["actor"],claim["id"],source_id=ids["source"],
        article_citation_id=ids["citation"],character="supports")
    review_assertion(db,ids["actor"],claim["id"],status="confirmed",public=True,
        argument="Синтетическое свидетельство",evidence_ids=[proof.id])
    add_event(db,ids["root"],ids["root_article"],"Ранняя дата "+suffix,"exact",1890,source_id=ids["source"])
    add_event(db,ids["root"],ids["root_article"],"Поздняя дата "+suffix,"circa",1920)
    add_event(db,ids["root"],ids["root_article"],"Открытая граница "+suffix,"before",1930)
    db.commit()
    return ids,suffix

@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class A14PostgresTests(unittest.TestCase):
    def test_bounded_card_selection_and_live_graph_revocation(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        with SessionFactory() as db:
            ids,suffix=seed_card(db)
            hidden=Article(title="Скрытый материал",slug="a14-hidden-"+suffix,status="draft",content="<p>Фикстура</p>")
            db.add(hidden);db.flush()
            events=[HistoricalEvent(event_type="service",title="Скрытое событие",date_qualifier="exact",start_year=1890,
                        origin_article_id=hidden.id,participants=[HistoricalEventParticipant(entity_id=ids["root"])])
                    for _ in range(305)]
            db.add_all(events);db.commit()
        with SessionFactory() as db:
            statements=[]
            conn=db.connection()
            def observe(*args):statements.append(args[2])
            event.listen(conn,"before_cursor_execute",observe)
            try:
                first=public_entity_timeline(db,ids["root"],start=1889,end=1891)
                second=public_entity_timeline(db,ids["root"],start=1919,end=1921)
            finally:event.remove(conn,"before_cursor_execute",observe)
            self.assertEqual((len(first),len(second)),(2,2))
            self.assertLessEqual(len(statements),6)
            self.assertTrue(any(item.uncertain for item in second))
            self.assertEqual(sum(bool(item.citations) for item in first),1)
            with self.assertRaises(TimelineLimit):public_entity_timeline(db,ids["root"],start=1889,end=1891,max_events=1)
            self.assertEqual(len(public_genealogy(db,public_person(db,ids["root_slug"]),1).edges),1)
            db.delete(db.get(ArticleCitation,ids["citation"]));db.commit()
        with SessionFactory() as db:
            self.assertFalse(public_genealogy(db,public_person(db,ids["root_slug"]),1).edges)
            db.get(Article,ids["root_article"]).status="draft";db.commit()
        with SessionFactory() as db:
            self.assertFalse(public_entity_timeline(db,ids["root"]))
