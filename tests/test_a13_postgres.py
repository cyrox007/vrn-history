"""A13 on the dedicated migrated integration database, no network sources."""
import os
import unittest
from uuid import uuid4
from database import SessionFactory
from setting import config
from components.models import Article, ArticleProfile, HistoricalEntity, HistoricalEvent, HistoricalEventParticipant, User, ResearchSource, ArticleCitation, EventCitation
from services.public_search import ranked_public_identities
from services.structured_search import public_comparison_chronology
from services.historical_assertions import create_group, create_assertion, add_evidence, review_assertion
from services.public_historical_assertions import compare_public_entity_assertions

def seed(db):
    suffix=uuid4().hex[:8]
    actor=User.create_user(db,"a13-"+suffix,"a13-"+suffix+"@example.test","synthetic-password",role="admin")
    article=Article(title="Публикация "+suffix,slug="a13-"+suffix,content="<p>Фикстура</p>",status="published",author_id=actor.id)
    person=HistoricalEntity(kind="person",canonical_name="Иван Петров "+suffix,slug="a13-person-"+suffix)
    article.profile=ArticleProfile(kind="person",entity=person,alternate_names="Іоаннъ Петровъ "+suffix,church_rank="Диакон")
    draft=Article(title="Закрытая публикация "+suffix,slug="a13-draft-"+suffix,content="<p>Закрытая фикстура</p>",status="draft",author_id=actor.id)
    draft.profile=ArticleProfile(kind="person",entity=person,alternate_names="Секретноеимя "+suffix)
    db.add_all([article,draft]);db.flush()
    group=create_group(db,actor.id,person.id,"birth_date","birth")
    citations=[]
    for year,status in ((1890,"confirmed"),(1891,"disputed")):
        source=ResearchSource(title=f"Источник {year} "+suffix,source_type="archive",fingerprint=uuid4().hex)
        cite=ArticleCitation(source=source,article=article,pages=str(year));db.add(cite);db.flush();citations.append(cite.id)
        a=create_assertion(db,actor.id,group.id,value_kind="date",
            date={"date_qualifier":"exact","start_year":year},origin_article_id=article.id)
        proof=add_evidence(db,actor.id,a.id,source_id=source.id,article_citation_id=cite.id,character="supports")
        review_assertion(db,actor.id,a.id,status=status,public=True,argument="Фикстура",evidence_ids=[proof.id])
    event=HistoricalEvent(event_type="service",title="Свидетельство "+suffix,date_qualifier="circa",start_year=1900,origin_article_id=article.id)
    event.participants=[HistoricalEventParticipant(entity_id=person.id)]
    event.citations=[EventCitation(source_id=cite.source_id,pages="42",quote="Прямая цитата "+suffix)]
    db.add(event);db.flush()
    return suffix,person.id,article.id,citations[-1]

@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class A13PostgresTests(unittest.TestCase):
    def test_published_lookup_and_live_comparison(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        with SessionFactory() as db:
            suffix,person_id,article_id,citation_id=seed(db)
            db.commit()
        try:
            with SessionFactory() as db:
                self.assertEqual([m.entity_id for m in ranked_public_identities(db,"Иоанн Петров "+suffix)],[person_id])
                self.assertEqual(ranked_public_identities(db,"Секретноеимя "+suffix),[])
                self.assertEqual(len(compare_public_entity_assertions(db,person_id)[0].alternatives),2)
                self.assertEqual(len(public_comparison_chronology(db,person_id)),1)
            with SessionFactory() as db:
                db.delete(db.get(ArticleCitation,citation_id));db.commit()
            with SessionFactory() as db:
                self.assertEqual(len(compare_public_entity_assertions(db,person_id)[0].alternatives),1)
                db.get(Article,article_id).status="draft";db.commit()
            with SessionFactory() as db:
                self.assertEqual(ranked_public_identities(db,"Иоанн Петров "+suffix),[])
                self.assertEqual(compare_public_entity_assertions(db,person_id),())
                self.assertEqual(public_comparison_chronology(db,person_id),())
        finally:
            # Offline isolated test DB destroyed by runner.
            pass
