"""Real PostgreSQL: migration, lock and exact live raster binding."""
import os
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from database import engine
from setting import config
from components.models import ArchivePage,Article,HistoricalMapCalibration,User
from services.archive_pages import replace_page_scan,change_page_visibility
from services.map_calibration import save_calibration,public_calibration_bytes,public_calibrations
from services.research_review import ReviewConflict
from test_parish_history import seed
from test_map_calibration import prepare_map,form_for,synthetic_map
from test_archive_pages import sample_scan

class MapCalibrationPostgresTests(TestCase):
    @__import__('unittest').skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
    def test_exact_binding_lock_and_rollback_guard(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration");self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_a083_"+uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a065_a10_a12_merge")
                    command.upgrade(cfg,"head");command.downgrade(cfg,"a065_a10_a12_merge");command.upgrade(cfg,"head")
                    with target.connect() as conn:self.assertEqual(("a083_map_calibration",),MigrationContext.configure(conn).get_current_heads())
                    with factory() as db:
                        actor=User.create_user(db,"calibration-admin","calibration@example.test","synthetic-password",role="admin")
                        article=Article(title="Учебный источник",slug="a083-fixture",status="published",content="<p>Учебный текст.</p>",author_id=actor.id)
                        db.add(article);db.flush();ids=seed(db,actor,article);db.commit();oid,_=prepare_map(db,ids)
                    with factory() as blocker,factory() as db:
                        blocker.get(ArchivePage,ids["page"],with_for_update=True)
                        with self.assertRaises(ReviewConflict):save_calibration(db,ids["actor"],ids["church"],oid,form_for())
                        db.rollback();blocker.rollback()
                    with factory() as db:
                        row,changed=save_calibration(db,ids["actor"],ids["church"],oid,form_for());db.commit()
                        self.assertTrue(changed);cid,version=row.id,row.version
                        self.assertEqual(synthetic_map(),public_calibration_bytes(db,cid,version).scan_data)
                        self.assertEqual([oid],list(public_calibrations(db,[oid],1901,1901)[0]))
                        page=db.get(ArchivePage,ids["page"])
                        replace_page_scan(db,ids["actor"],ids["source"],page.id,expected_revision=page.revision,
                            reason="Другой учебный скан",stream=BytesIO(sample_scan(size=(400,320))));db.commit()
                        page=db.get(ArchivePage,ids["page"]);change_page_visibility(db,ids["actor"],ids["source"],page.id,public=True,expected_revision=page.revision);db.commit()
                        self.assertIsNone(public_calibration_bytes(db,cid,version));self.assertEqual(({},False),public_calibrations(db,[oid],1901,1901))
                        self.assertEqual("<p>Учебный текст.</p>",db.get(Article,ids["article"]).content)
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,"a065_a10_a12_merge")
                    with factory() as db:self.assertIsNotNone(db.get(HistoricalMapCalibration,cid))
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
