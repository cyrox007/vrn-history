"""Real PostgreSQL: A08.2 migration, source scan race and public route."""
import os
from datetime import datetime
import unittest
from unittest.mock import patch
from uuid import uuid4
from io import BytesIO
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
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
    def test_stale_scan_rows_do_not_consume_live_cap(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration");self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_a082_cap_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a082_historical_maps")
                    with factory() as db:
                        actor=User.create_user(db,"maps-cap-admin","maps-cap@example.test","synthetic-password",role="admin")
                        article=Article(title="Старый документ",slug="a082-cap-fixture",status="published",content="<p>Старый текст.</p>",author_id=actor.id)
                        db.add(article);db.flush();ids=seed(db,actor,article,legacy_archive=True);db.commit()
                        c=db.get(ArticleCitation,ids["citation"]);old_pages=sa.Table("archive_pages",sa.MetaData(),autoload_with=db.connection())
                        p=db.execute(sa.select(old_pages.c.id,old_pages.c.sha256).where(old_pages.c.id==ids["page"])).one()
                        other=ArticleCitation(source=c.source,article=c.article,pages=c.pages,quote="Другая цитата",note="До изменения")
                        db.add(other);db.flush();other_id=other.id
                        from services.research_locator import digest
                        table=sa.Table("historical_geography_observations",sa.MetaData(),autoload_with=target)
                        def prior(i,kind="historical_map",revision=1,citation=None):
                            witness=citation or c
                            v=dict(kind=kind,label=f"Карта {i}" if kind=="historical_map" else "Действующее место",
                                   start_year=1901,end_year=1901,precision="approximate",latitude=51. if kind=="position" else None,
                                   longitude=39. if kind=="position" else None,vertices=None,entity_id=ids["church"],
                                   citation_id=witness.id,source_article_id=witness.article_id,source_id=witness.source_id,citation_token=citation_token(witness,witness.article,witness.source))
                            mv=dict(map_page_id=p.id,map_page_revision=revision,map_page_sha256=p.sha256) if kind=="historical_map" else dict(map_page_id=None,map_page_revision=None,map_page_sha256=None)
                            return dict(v,**mv,fingerprint=digest(dict(v,**mv) if kind=="historical_map" else v),
                                        active=True,version=1,reviewed_by=actor.id,reviewed_at=datetime.utcnow())
                        db.execute(table.insert(),[prior(i) for i in range(305)]+[prior(305,revision=2),prior(306,"position"),prior(307,citation=other)])
                        db.commit()
                    command.upgrade(cfg,"a081_r01_live_binding")
                    with factory() as db:
                        db.get(ArticleCitation,other_id).note="Изменено между миграциями";db.commit()
                    command.upgrade(cfg,"head")
                    with target.connect() as conn:self.assertEqual(1,len(MigrationContext.configure(conn).get_current_heads()))
                    with factory() as db:
                        self.assertEqual(([],True),public_observations(db,1901,1901))
                        first=db.query(HistoricalGeographyObservation).filter_by(label="Карта 0").one()
                        self.assertEqual("С. 42",first.map_page_locator);self.assertEqual(1,first.version)
                        bad=db.query(HistoricalGeographyObservation).filter_by(label="Карта 305").one()
                        self.assertIsNone(bad.map_page_locator)
                        between=db.query(HistoricalGeographyObservation).filter_by(label="Карта 307").one()
                        self.assertIsNone(between.map_page_locator)
                        c=db.get(ArticleCitation,ids["citation"]);page=db.get(ArchivePage,ids["page"])
                        form=dict(kind="historical_map",label=first.label,start_year=1901,end_year=1901,precision="approximate",
                            citation_id=c.id,citation_token=citation_token(c,c.article,c.source),expected_version=1,
                            map_page_id=page.id,map_page_revision=page.revision,map_page_sha256=page.sha256)
                        _,changed=save_observation(db,ids["actor"],ids["church"],MultiDict(form),first.id);db.commit()
                        self.assertFalse(changed)
                        replace_page_scan(db,ids["actor"],ids["source"],ids["page"],expected_revision=1,reason="Другой скан",stream=BytesIO(sample_scan(size=(50,40))))
                        db.commit();change_page_visibility(db,ids["actor"],ids["source"],ids["page"],public=True,expected_revision=2);db.commit()
                        statements=[];conn=db.connection()
                        def observe(*args):statements.append(args[2])
                        sa.event.listen(conn,"before_cursor_execute",observe)
                        try:rows,overflow=public_observations(db,1901,1901)
                        finally:sa.event.remove(conn,"before_cursor_execute",observe)
                        self.assertFalse(overflow);self.assertEqual(["Действующее место"],[r[0].label for r in rows])
                        self.assertEqual(1,len(statements));self.assertNotIn("scan_data",statements[0])
                        p=db.get(ArchivePage,ids["page"],populate_existing=True)
                        form.update(map_page_revision=p.revision,map_page_sha256=p.sha256)
                        row,changed=save_observation(db,ids["actor"],ids["church"],MultiDict(form),first.id);db.commit()
                        self.assertTrue(changed);self.assertEqual(2,row.version);self.assertEqual(2,len(public_observations(db,1901,1901)[0]))
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,"a082_historical_maps")
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))

    def test_existing_observation_and_exact_scan_binding(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration");self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_a082_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a081_historical_geography")
                    command.upgrade(cfg,"head");command.downgrade(cfg,"a081_historical_geography")
                    # Seed a genuine earlier row using SQLAlchemy Core reflected old schema, never pretend A08.2 columns existed.
                    with factory() as db:
                        actor=User.create_user(db,"route-admin","route@example.test","synthetic-password",role="admin")
                        article=Article(title="Историческое свидетельство",slug="a082-fixture",status="published",content="<p>Старый текст.</p>",author_id=actor.id)
                        db.add(article);db.flush();ids=seed(db,actor,article,legacy_archive=True);db.commit()
                        c=db.get(ArticleCitation,ids["citation"]);token=citation_token(c,c.article,c.source)
                        from services.research_locator import digest
                        values=dict(entity_id=ids["church"],kind="position",label="Старая координата",start_year=1800,end_year=1950,
                            latitude=51.,longitude=39.,precision="approximate",vertices=None,citation_id=c.id,source_article_id=c.article_id,
                            source_id=c.source_id,citation_token=token)
                        old=sa.Table("historical_geography_observations",sa.MetaData(),autoload_with=target)
                        db.execute(old.insert().values(**values,fingerprint=digest(values),active=True,version=1,reviewed_by=actor.id,
                            reviewed_at=sa.func.now()));db.commit()
                    command.upgrade(cfg,"head")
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
