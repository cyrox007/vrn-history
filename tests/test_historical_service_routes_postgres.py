"""Real PostgreSQL: A08.2 migration, source scan race and public route."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4
from io import BytesIO
from alembic import command
from alembic.config import Config
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from werkzeug.datastructures import MultiDict
from database import engine
from setting import config
from components.models import ArchivePage,Article,ArticleCitation,HistoricalEntity,HistoricalGeographyObservation,User
from services.dictionary import citation_token
from services.geography_observations import save_observation,public_observations
from services.archive_pages import replace_page_scan,change_page_visibility
from services.genealogy import public_person
from services.research_review import ReviewConflict
from services.service_routes import public_service_route
from test_parish_history import seed
from test_historical_service_routes import save_position,add_event
from test_archive_pages import sample_scan

@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class HistoricalServiceRoutePostgresTests(unittest.TestCase):
    def test_existing_observation_and_exact_scan_binding(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration");self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_a082_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a081_historical_geography")
                    # Seed a genuine earlier row using SQLAlchemy Core reflected old schema, never pretend A08.2 columns existed.
                    with factory() as db:
                        actor=User.create_user(db,"route-admin","route@example.test","synthetic-password",role="admin")
                        article=Article(title="Историческое свидетельство",slug="a082-fixture",status="published",content="<p>Старый текст.</p>",author_id=actor.id)
                        db.add(article);db.flush();ids=seed(db,actor,article);db.commit()
                        c=db.get(ArticleCitation,ids["citation"]);token=citation_token(c,c.article,c.source)
                        from services.research_locator import digest
                        values=dict(entity_id=ids["church"],kind="position",label="Старая координата",start_year=1800,end_year=1950,
                            latitude=51.,longitude=39.,precision="approximate",vertices=None,citation_id=c.id,source_article_id=c.article_id,
                            source_id=c.source_id,citation_token=token)
                        old=sa.Table("historical_geography_observations",sa.MetaData(),autoload_with=target)
                        db.execute(old.insert().values(**values,fingerprint=digest(values),active=True,version=1,reviewed_by=actor.id,
                            reviewed_at=sa.func.now()));db.commit()
                    command.upgrade(cfg,"head");command.downgrade(cfg,"a081_historical_geography");command.upgrade(cfg,"head")
                    with factory() as db:
                        old=db.query(HistoricalGeographyObservation).one()
                        self.assertEqual(51,old.latitude);self.assertIsNone(old.map_page_id)
                        c=db.get(ArticleCitation,ids["citation"]);p=db.get(ArchivePage,ids["page"])
                        form=MultiDict(dict(kind="historical_map",label="Исторический оригинал",start_year=1901,end_year=1901,precision="unknown",
                            citation_id=c.id,citation_token=citation_token(c,c.article,c.source),expected_version=0,
                            map_page_id=p.id,map_page_revision=p.revision,map_page_sha256=p.sha256))
                    with factory() as blocker,factory() as db:
                        blocker.get(ArchivePage,ids["page"],with_for_update=True)
                        with self.assertRaises(ReviewConflict):save_observation(db,ids["actor"],ids["church"],form)
                        db.rollback();blocker.rollback()
                    with factory() as db:
                        row,changed=save_observation(db,ids["actor"],ids["church"],form);db.commit();self.assertTrue(changed)
                        add_event(db,ids,"Проверенное служение",year=1901)
                        p=public_person(db,db.get(HistoricalEntity,ids["person"]).slug)
                        self.assertEqual(51,public_service_route(db,p,1901,1901)[0][0]["stops"][0]["point"]["latitude"])
                        self.assertEqual(2,len(public_observations(db)[0]))
                        replace_page_scan(db,ids["actor"],ids["source"],ids["page"],expected_revision=1,reason="Другой скан",stream=BytesIO(sample_scan(size=(50,40))))
                        db.commit();change_page_visibility(db,ids["actor"],ids["source"],ids["page"],public=True,expected_revision=2);db.commit()
                        self.assertEqual(1,len(public_observations(db)[0]))
                        self.assertEqual("<p>Старый текст.</p>",db.get(Article,ids["article"]).content)
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,"a081_historical_geography")
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
