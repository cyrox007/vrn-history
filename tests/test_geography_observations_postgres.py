"""Real PostgreSQL: A08 additive migration and atomic concurrent confirmation."""
import os
from datetime import datetime
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch
from werkzeug.datastructures import MultiDict
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy.orm import sessionmaker
from components.models import (Article,ArticleCitation,ResearchSource,HistoricalEntity,HistoricalEntityGeography,
    HistoricalGeographyObservation,User,UserActivity)
from components.models.research import ArticleProfile
from services.dictionary import citation_token
from services.citation_binding import citation_snapshot
from services.research_locator import digest
from services.geography_observations import save_observation,public_observations
from services.research_review import ReviewConflict
from database import engine
from setting import config

@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class GeographyObservationPostgresTests(unittest.TestCase):
    def test_live_cap_and_exact_old_snapshot_migration(self):
        self.assertEqual("vrn_history_integration",config.DB_NAME);self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_geography_cap_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a081_historical_geography")
                    with factory() as db:
                        admin=User.create_user(db,"cap-admin","cap@example.test","synthetic-password",role="admin")
                        article=Article(title="Старая статья",slug="fixture-cap",status="published",content="<p>Исходный текст.</p>",author_id=admin.id)
                        entity=HistoricalEntity(kind="place",canonical_name="Приёмка лимита",slug="fixture-cap-place",primary_article=article)
                        article.profile=ArticleProfile(kind="article",entity=entity)
                        source=ResearchSource(title="Источник приёмки лимита",source_type="archive",fingerprint=uuid4().hex)
                        stale=ArticleCitation(source=source,article=article,pages="21",quote="Исходная цитата",note="Исходное примечание")
                        valid=ArticleCitation(source=source,article=article,pages="22",quote="Другая цитата",note=None)
                        db.add_all([article,stale,valid]);db.flush()
                        ids=(admin.id,article.id,entity.id,stale.id,valid.id)
                        table=sa.Table("historical_geography_observations",sa.MetaData(),autoload_with=target)
                        def prior(c,label):
                            base=dict(kind="name",label=label,start_year=1901,end_year=1901,precision="exact",
                                latitude=None,longitude=None,vertices=None,entity_id=entity.id,citation_id=c.id,source_article_id=article.id,
                                source_id=source.id,citation_token=citation_token(c,article,source))
                            return dict(base,fingerprint=digest(base),active=True,version=1,reviewed_by=admin.id,reviewed_at=datetime.utcnow())
                        db.execute(table.insert(),[prior(stale,f"Скоро устареет {i}") for i in range(305)]+
                            [prior(valid,"Альтернатива 1"),prior(valid,"Альтернатива 2"),
                             {**prior(valid,"Непроверенный старый token"),"citation_token":"0"*64}])
                        db.commit()
                    command.upgrade(cfg,"head")
                    with target.connect() as conn:self.assertEqual(1,len(MigrationContext.configure(conn).get_current_heads()))
                    admin,article,entity,stale_id,valid_id=ids
                    with factory() as db:
                        self.assertEqual(([],True),public_observations(db,1901,1901))
                        first=db.query(HistoricalGeographyObservation).filter_by(label="Скоро устареет 0").one()
                        self.assertEqual(1,first.version);self.assertIsNotNone(first.citation_key)
                        first_fingerprint=first.fingerprint
                        bad=db.query(HistoricalGeographyObservation).filter_by(label="Непроверенный старый token").one()
                        self.assertIsNone(bad.citation_key)
                        db.get(ArticleCitation,stale_id).note="Изменено";db.commit()
                        statements=[]
                        conn=db.connection()
                        def count(*args):statements.append(args[2])
                        sa.event.listen(conn,"before_cursor_execute",count)
                        try:rows,overflow=public_observations(db,1901,1901)
                        finally:sa.event.remove(conn,"before_cursor_execute",count)
                        self.assertFalse(overflow);self.assertEqual(["Альтернатива 1","Альтернатива 2"],[r[0].label for r in rows])
                        self.assertEqual(len(statements),1)
                        self.assertEqual(first_fingerprint,first.fingerprint);self.assertEqual(1,first.version)
                        # Capacity is evaluated after current evidence, never by slicing competing alternatives.
                        c=db.get(ArticleCitation,valid_id);snapshot=citation_snapshot(c,c.article,c.source)
                        def live(i):
                            values=dict(kind="name",label=f"Действующая версия {i}",start_year=1901,end_year=1901,precision="exact",
                                latitude=None,longitude=None,vertices=None,entity_id=entity,**snapshot)
                            return HistoricalGeographyObservation(**values,fingerprint=digest(values),active=True,version=1,reviewed_by=admin)
                        db.add_all([live(i) for i in range(298)]);db.commit()
                        rows,overflow=public_observations(db,1901,1901)
                        self.assertFalse(overflow);self.assertEqual(300,len(rows))
                        db.add(live(298));db.commit();self.assertEqual(([],True),public_observations(db,1901,1901))
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,"a081_historical_geography")
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))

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
