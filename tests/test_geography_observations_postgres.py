"""Real PostgreSQL: A08 additive migration and atomic concurrent confirmation."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch
from werkzeug.datastructures import MultiDict
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker
from components.models import (Article,ArticleCitation,ResearchSource,HistoricalEntity,HistoricalEntityGeography,
    HistoricalGeographyObservation,User,UserActivity)
from components.models.research import ArticleProfile
from services.dictionary import citation_token
from services.geography_observations import save_observation,public_observations
from services.research_review import ReviewConflict
from database import engine
from setting import config

@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class GeographyObservationPostgresTests(unittest.TestCase):
    def test_migration_and_concurrent_confirmation(self):
        self.assertEqual("vrn_history_integration",config.DB_NAME);self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_geography_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a07_dictionary")
                    with factory() as db:
                        admin=User.create_user(db,"geo-admin","geo@example.test","synthetic-password",role="admin")
                        a=Article(title="Старая статья",slug="fixture-geo",status="published",content="<p>Исходный текст.</p>",author_id=admin.id)
                        e=HistoricalEntity(kind="place",canonical_name="Приёмка",slug="fixture-place",primary_article=a)
                        e.geography=HistoricalEntityGeography(latitude=52,longitude=40,label="Старая точка",precision="approximate")
                        a.profile=ArticleProfile(kind="article",entity=e)
                        source=ResearchSource(title="Источник приёмки",source_type="archive",fingerprint=uuid4().hex)
                        c=ArticleCitation(source=source,article=a,pages="21")
                        db.add_all([a,c]);db.flush();ids=(admin.id,a.id,e.id,c.id);db.commit()
                    command.upgrade(cfg,"head");command.downgrade(cfg,"a07_dictionary");command.upgrade(cfg,"head")
                    admin,article,entity,citation=ids
                    with factory() as db:
                        self.assertEqual("<p>Исходный текст.</p>",db.get(Article,article).content)
                        self.assertEqual(52,db.get(HistoricalEntityGeography,entity).latitude)
                        c=db.get(ArticleCitation,citation)
                        form=dict(kind="name",label="Старое название",start_year="1820",end_year="1820",precision="exact",
                                  citation_id=citation,citation_token=citation_token(c,c.article,c.source),expected_version=0)
                    barrier=Barrier(2)
                    def confirm(_):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            _,changed=save_observation(db,admin,entity,MultiDict(form));db.commit();return changed
                    with ThreadPoolExecutor(max_workers=2) as workers:self.assertEqual([False,True],sorted(workers.map(confirm,range(2))))
                    with factory() as db:
                        self.assertEqual(1,db.query(HistoricalGeographyObservation).count())
                        self.assertEqual(1,db.query(UserActivity).filter_by(action="geography.confirm").count())
                        self.assertEqual(1,len(public_observations(db,1820,1820)[0]))
                        self.assertEqual([],public_observations(db,1821,1821)[0])
                    with factory() as blocker,factory() as db:
                        blocker.get(ArticleCitation,citation,with_for_update=True)
                        with self.assertRaises(ReviewConflict):save_observation(db,admin,entity,MultiDict(form))
                        db.rollback();blocker.rollback()
                    with factory() as db:
                        db.get(ArticleCitation,citation).pages="22";db.commit();self.assertEqual([],public_observations(db)[0])
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,"a07_dictionary")
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
