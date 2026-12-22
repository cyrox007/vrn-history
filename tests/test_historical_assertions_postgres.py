"""Проверка обновления заполненной А01, целостности и отката А02.1."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from database import engine
from setting import config
from components.models import (Article, User, HistoricalEntity, ResearchSource, ArticleCitation,
                               HistoricalRelation, HistoricalRelationEvidence)
from services.historical_assertions import create_group, create_assertion, add_evidence, review_assertion


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class HistoricalAssertionsPostgresTests(unittest.TestCase):
    def test_populated_upgrade_and_downgrade(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        name = "vrn_assertions_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            self.exercise(name)
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def exercise(self, name):
        cfg = Config("alembic.ini")
        with patch.object(config,"DB_NAME",name):
            target = sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
            try:
                command.upgrade(cfg,"72ab4d6e8f91")
                # До миграции отражаем старую схему (без новых nullable полей).
                with target.begin() as conn:
                    md = sa.MetaData()
                    tables = {n:sa.Table(n,md,autoload_with=conn) for n in
                              ("users","articles","historical_entities","research_sources","article_citations",
                               "historical_relations","historical_relation_evidence")}
                    from datetime import datetime
                    now=datetime.utcnow()
                    def insert(name, **values):
                        t=tables[name]
                        return conn.scalar(t.insert().values(**values).returning(t.c.id))
                    user=insert("users",username="testadmin",email="test@example.test",hash_password="fixture",user_data={"role":"admin"})
                    article=insert("articles",title="До А02",slug="before-a02",content="<p>Исходник</p>",
                                   status="published",author_id=user,created_at=now,updated_at=now)
                    entity=insert("historical_entities",kind="person",canonical_name="Иоанн",slug="person-a02",
                                  primary_article_id=article,created_at=now,updated_at=now)
                    other=insert("historical_entities",kind="person",canonical_name="Пётр",slug="peter-a02",
                                 created_at=now,updated_at=now)
                    source=insert("research_sources",source_type="archive",title="Архив",fingerprint="a"*64,
                                  created_at=now,updated_at=now)
                    citation=insert("article_citations",article_id=article,source_id=source,citation_key=str(uuid4()),position=0)
                    relation=insert("historical_relations",source_entity_id=entity,target_entity_id=other,
                                    relation_type="parent",created_at=now,updated_at=now)
                    old=insert("historical_relation_evidence",relation_id=relation,origin_article_id=article,created_at=now)
                command.upgrade(cfg,"head")
                with Session(target) as db:
                    self.assertEqual(db.get(Article,article).content,"<p>Исходник</p>")
                    self.assertIsNone(db.get(HistoricalRelationEvidence,old).source_id)
                    group=create_group(db,user,entity,"birth_date","birth")
                    a=create_assertion(db,user,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1900})
                    b=create_assertion(db,user,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1901})
                    e=add_evidence(db,user,a.id,source_id=source,article_citation_id=citation,character="supports")
                    review_assertion(db,user,a.id,status="confirmed",primary=True,argument="Проверено",evidence_ids=[e.id])
                    review_assertion(db,user,b.id,primary=True,argument="Альтернатива")
                    self.assertFalse(a.is_primary)
                    self.assertTrue(b.is_primary)
                    self.assertEqual(db.query(ResearchSource).count(),1)
                    db.commit()
                command.downgrade(cfg,"72ab4d6e8f91")
                with target.connect() as conn:
                    self.assertNotIn("historical_assertions",sa.inspect(conn).get_table_names())
                    self.assertEqual(conn.scalar(sa.select(tables["articles"].c.content)),"<p>Исходник</p>")
                    self.assertEqual(conn.scalar(sa.select(tables["article_citations"].c.id)),citation)
                    self.assertEqual(conn.scalar(sa.select(tables["historical_relation_evidence"].c.id)),old)
            finally:
                target.dispose()
