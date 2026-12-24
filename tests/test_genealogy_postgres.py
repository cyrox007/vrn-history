"""Родственные связи на PostgreSQL: независимые транзакции и отзыв источника."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command as migrate
from alembic.config import Config
from sqlalchemy.orm import Session

from components.models import (Article, ArticleProfile, ArticleCitation, HistoricalEntity, HistoricalRelation,
    HistoricalAssertion, HistoricalAssertionGroup, AssertionEvidence, HistoricalRelationEvidence, ResearchSource, User)
from database import engine
from services.genealogy import public_person, public_genealogy
from services.historical_editor import command
from services.historical_assertions import add_evidence, review_assertion
from services.research_review import ReviewConflict
from setting import config


def seed_genealogy(db, suffix):
    actor = User.create_user(db, "genealog-"+suffix, "gen-"+suffix+"@example.test", "synthetic-password")
    root_article=Article(title="Лабораторная исходная персона",slug="gene-root-"+suffix,status="published",
                         content="<p>Материал.</p>",author=actor)
    target_article=Article(title="Лабораторный родственник "+suffix,slug="gene-target-"+suffix,status="published",
                           content="<p>Материал.</p>",author=actor)
    root=HistoricalEntity(kind="person",canonical_name=root_article.title,slug=root_article.slug,primary_article=root_article)
    target=HistoricalEntity(kind="person",canonical_name=target_article.title,slug=target_article.slug,primary_article=target_article)
    root_article.profile=ArticleProfile(kind="person",entity=root)
    target_article.profile=ArticleProfile(kind="person",entity=target)
    source=ResearchSource(source_type="archive",title="Лабораторное свидетельство "+suffix, fingerprint=uuid4().hex*2)
    citation=ArticleCitation(source=source,article=root_article,pages="27")
    db.add_all([root,target,citation])
    db.flush()
    return dict(actor=actor.id, username=actor.username, root=root.id, root_slug=root.slug, root_article=root_article.id,
                target=target.id,target_slug=target.slug,target_article=target_article.id,target_name=target.canonical_name,
                source=source.id,source_name=source.title,citation=citation.id)


@unittest.skipUnless(os.environ.get("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class GenealogyPostgresTests(unittest.TestCase):
    def test_large_incident_graph_is_bounded_and_batched(self):
        import time
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        name="vrn_genealogy71_scale_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                try:
                    migrate.upgrade(Config("alembic.ini"),"head")
                    with Session(target) as db:
                        ids=seed_genealogy(db,uuid4().hex[:8])
                        people=[]
                        for n in range(251):
                            article=Article(title=f"Персона {n}",slug=f"gene-scale-{n}",status="published",
                                content="<p>Синтетический материал.</p>",author_id=ids["actor"])
                            person=HistoricalEntity(kind="person",canonical_name=article.title,slug=article.slug,primary_article=article)
                            article.profile=ArticleProfile(kind="person",entity=person)
                            people.append(person)
                        group=HistoricalAssertionGroup(entity_id=ids["root"],assertion_type="kinship",fact_key="Братья/сёстры")
                        db.add_all([*people,group]);db.flush()
                        relations=[HistoricalRelation(source_entity_id=ids["root"],target_entity_id=person.id,relation_type="sibling_of")
                            for person in people]
                        db.add_all(relations);db.flush()
                        claims=[HistoricalAssertion(group_id=group.id,value_kind="relation",value_text="Связь",
                            relation_id=r.id,origin_article_id=ids["root_article"],status="confirmed",is_public=True) for r in relations]
                        db.add_all([*claims,*[HistoricalRelationEvidence(relation_id=r.id,origin_article_id=ids["root_article"]) for r in relations]])
                        db.flush()
                        db.add_all([AssertionEvidence(assertion_id=a.id,source_id=ids["source"],
                            article_citation_id=ids["citation"],character="supports") for a in claims])
                        # Посторонние данные научного аппарата не участвуют.
                        db.add_all([HistoricalAssertion(group_id=group.id,value_kind="text",value_text=f"Факт {n}") for n in range(1000)])
                        db.commit()
                    statements=[]
                    def observe(conn,cursor,statement,parameters,context,executemany):
                        statements.append(statement)
                    sa.event.listen(target,"before_cursor_execute",observe)
                    try:
                        with Session(target) as db:
                            started=time.perf_counter()
                            first=public_genealogy(db,public_person(db,ids["root_slug"]),3)
                            elapsed=(time.perf_counter()-started)*1000
                    finally:
                        sa.event.remove(target,"before_cursor_execute",observe)
                    self.assertTrue(first.incomplete)
                    self.assertEqual((len(first.people),len(first.edges)),(100,99))
                    self.assertLessEqual(len(statements),22)
                    self.assertFalse(any(s.lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for s in statements))
                    with Session(target) as db:
                        again=public_genealogy(db,public_person(db,ids["root_slug"]),3)
                        self.assertEqual([edge.id for edge in first.edges],[edge.id for edge in again.edges])
                    print(f"A04_SCALE: incident=251 unrelated_claims=1000 nodes={len(first.people)} edges={len(first.edges)} SQL={len(statements)} ms={elapsed:.2f} bounded=PASS")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_symmetric_relation_concurrency_and_live_revocation(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        name="vrn_genealogy71_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                try:
                    migrate.upgrade(Config("alembic.ini"),"head")
                    migrate.check(Config("alembic.ini"))
                    with Session(target) as db:
                        ids=seed_genealogy(db,uuid4().hex[:8])
                        db.commit()
                    pairs=((ids["root"],ids["target"],ids["root_article"]),
                           (ids["target"],ids["root"],ids["target_article"]))
                    barrier=Barrier(2)
                    def worker(pair, wait=True):
                        with Session(target) as db:
                            if wait:
                                barrier.wait(timeout=10)
                            try:
                                data=command(db,ids["actor"],pair[2],{
                                    "operation":"genealogy","entity_id":pair[0],"target_id":pair[1],
                                    "relation_type":"spouse_of","direction":"outgoing"})
                                db.commit()
                                return ("ok",data["groups"][0]["assertions"][0]["id"])
                            except (ReviewConflict,sa.exc.IntegrityError):
                                db.rollback()
                                return ("conflict",None)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        results=list(pool.map(worker,pairs))
                    self.assertIn("ok",[r[0] for r in results])
                    for i,result in enumerate(results):
                        if result[0]=="conflict":
                            results[i]=worker(pairs[i],False)
                    self.assertEqual([r[0] for r in results],["ok","ok"])
                    with Session(target) as db:
                        relation=db.scalars(sa.select(HistoricalRelation).where(HistoricalRelation.relation_type=="spouse_of")).one()
                        self.assertEqual((relation.source_entity_id,relation.target_entity_id),tuple(sorted((ids["root"],ids["target"]))))
                        self.assertEqual(db.query(HistoricalRelationEvidence).filter_by(relation_id=relation.id).count(),2)
                        self.assertEqual(db.query(HistoricalAssertion).filter_by(relation_id=relation.id).count(),2)
                        self.assertEqual(public_genealogy(db,public_person(db,ids["root_slug"])).edges,())
                        proof=add_evidence(db,ids["actor"],results[0][1],source_id=ids["source"],
                                           article_citation_id=ids["citation"],character="supports")
                        review_assertion(db,ids["actor"],results[0][1],status="confirmed", public=True,
                                         argument="Синтетическое свидетельство проверено",evidence_ids=[proof.id])
                        db.commit()
                    with Session(target) as reader:
                        root=public_person(reader,ids["root_slug"])
                        self.assertEqual(len(public_genealogy(reader,root).edges),1)
                        self.assertEqual(len(public_genealogy(reader,root).path(ids["target"])),1)
                        with Session(target) as writer:
                            # Реальный отзыв точной ссылки при сохранении источника.
                            writer.delete(writer.get(ArticleCitation,ids["citation"]))
                            writer.commit()
                        self.assertEqual(public_genealogy(reader,root).edges,())
                        self.assertIsNotNone(reader.get(ResearchSource,ids["source"]))
                    print("A04_PG: symmetric_race=PASS repeat=PASS unreviewed_hidden=PASS source_revocation=PASS")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))
