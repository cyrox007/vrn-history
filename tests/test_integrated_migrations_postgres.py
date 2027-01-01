"""Integration migration paths across independently reviewed feature branches."""
import os
import unittest
from datetime import datetime
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from components.models import (ArchiveOCR, Article, ResearchSource, ResearchWorkspaceItem,
                               User)
from database import engine
from a025_acceptance_fixtures import seed_legacy_archive_page
from hashlib import sha256
from setting import config
from test_archive_pages import sample_scan

BASE = "a082_r01_live_maps"
OCR = "a065_ocr_profiles"
WORKSPACE = "a10_research_workspace"
ROLE = "a10_researcher_role"
EMAIL = "a12_thematic_email"
MERGE = "a065_a10_a12_merge"
HEAD = "a20_system_mail_settings"
MAP_HEAD = "a083_map_calibration"


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class IntegratedMigrationPostgresTests(unittest.TestCase):
    def _heads(self, target):
        with target.connect() as conn:
            return set(MigrationContext.configure(conn).get_current_heads())

    def _seed(self, target, starts):
        with Session(target) as db:
            admin = User.create_user(db, "integration-admin", "integration-admin@example.test",
                                     "synthetic-password", role="admin")
            author = User.create_user(db, "integration-author", "integration-author@example.test",
                                      "synthetic-password", role="researcher" if ROLE in starts else "editor")
            db.add(Article(title="Историческое свидетельство",slug="migration-integrated",
                           content="<p>Исходный Ѳеодоръ</p>",status="published",author_id=author.id))
            if OCR in starts:
                source=ResearchSource(title="Синтетический архив",source_type="archive",fingerprint=uuid4().hex)
                db.add(source);db.flush()
                page = seed_legacy_archive_page(db, admin.id, source.id, locator="1", position=1, stream=BytesIO(sample_scan()))
                db.add(ArchiveOCR(page_id=page.id,revision=1,scan_sha256=page.sha256,status="recognized",
                                  attempts=1,engine="fixture",ocr_profile="lat",
                                  raw_text="Ἐν ἀρχῇ · Ѳеодоръ",
                                  model_provenance={"profile":"lat","model_sha256":{"lat":"0"*64},
                                                    "engine_version":"fixture","model_release":"fixture"}))
            if WORKSPACE in starts:
                db.add(ResearchWorkspaceItem(owner_id=author.id,kind="note",title="Личная",text="Запись"))
            if EMAIL in starts:
                # Seed the historical schema, not final ORM columns introduced
                # by A16; this preserves an existing real email consent.
                now=datetime.utcnow()
                db.execute(sa.text("INSERT INTO thematic_email_preferences(owner_id,enabled,enabled_at,email_binding,cursor_at,cursor_id) VALUES (:id,true,:now,:binding,:now,0)"),{"id":author.id,"now":now,"binding":sha256(author.email.strip().casefold().encode()).hexdigest()})
            db.commit()

    @staticmethod
    def _snapshot(target, columns=None):
        names=("users","articles","research_sources","archive_pages","archive_ocr","research_collections",
               "research_workspace_items","thematic_email_preferences","thematic_email_deliveries")
        with target.connect() as conn:
            meta=sa.MetaData()
            if columns is None:
                present=set(sa.inspect(conn).get_table_names())
                columns={name:tuple(c["name"] for c in sa.inspect(conn).get_columns(name))
                         for name in names if name in present}
            rows={}
            for name,colnames in columns.items():
                table=sa.Table(name,meta,autoload_with=conn)
                rows[name]=conn.execute(sa.select(*(table.c[col] for col in colnames))
                                        .order_by(*table.primary_key.columns)).all()
            return columns,rows

    def test_mergepoint_upgrades_from_master_and_every_previously_applied_branch(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        cfg=Config("alembic.ini")
        self.assertEqual([HEAD],ScriptDirectory.from_config(cfg).get_heads())
        self.assertEqual(MERGE,ScriptDirectory.from_config(cfg).get_revision(MAP_HEAD).down_revision)
        self.assertEqual(MAP_HEAD,ScriptDirectory.from_config(cfg).get_revision("a15_article_audio").down_revision)
        self.assertEqual("a15_article_audio",ScriptDirectory.from_config(cfg).get_revision("a16_telegram_channel").down_revision)
        self.assertEqual("a16_telegram_channel",ScriptDirectory.from_config(cfg).get_revision("a17_discussion").down_revision)
        self.assertEqual("a17_discussion",ScriptDirectory.from_config(cfg).get_revision("a18_archive_djvu").down_revision)
        self.assertEqual("a18_archive_djvu",ScriptDirectory.from_config(cfg).get_revision("a083_r01_map_fragment").down_revision)
        self.assertEqual("a083_r01_map_fragment",ScriptDirectory.from_config(cfg).get_revision("a19_social_links").down_revision)
        self.assertEqual("a19_social_links",ScriptDirectory.from_config(cfg).get_revision(HEAD).down_revision)
        for starts,guard in (
                ((BASE,),None),
                ((OCR,),"Откат утратит профиль"),
                ((WORKSPACE,),"Откат удалит личные материалы"),
                ((ROLE,),"Откат роли исследователя"),
                ((EMAIL,),"Откат удалит согласия"),
                ((OCR,ROLE,EMAIL),None)):
            with self.subTest(applied=starts):
                name="vrn_integrated_"+uuid4().hex
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
                try:
                    with patch.object(config,"DB_NAME",name):
                        target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                        try:
                            for start in starts:
                                command.upgrade(cfg,start)
                            self.assertEqual(set(starts),self._heads(target))
                            self._seed(target,starts)
                            columns,before=self._snapshot(target)
                            command.upgrade(cfg,"head")
                            self.assertEqual({HEAD},self._heads(target))
                            self.assertEqual(before,self._snapshot(target,columns)[1])
                            with target.connect() as conn:
                                self.assertEqual(10,next(c["type"].length for c in sa.inspect(conn).get_columns("users") if c["name"]=="role"))
                                self.assertIn("ocr_profile",{c["name"] for c in sa.inspect(conn).get_columns("archive_ocr")})
                                self.assertTrue({"research_workspace_items","thematic_email_preferences","thematic_email_deliveries","article_comments","article_narrations","system_mail_settings"}
                                                <=set(sa.inspect(conn).get_table_names()))
                            combined_columns,combined=self._snapshot(target)
                            if starts==(BASE,):
                                # A clean rollback/reapply is still legal.
                                command.downgrade(cfg,BASE)
                                self.assertEqual({BASE},self._heads(target))
                                self.assertEqual(before,self._snapshot(target,columns)[1])
                                command.upgrade(cfg,"head")
                                self.assertEqual({HEAD},self._heads(target))
                                self.assertEqual(combined,self._snapshot(target,combined_columns)[1])
                            else:
                                # All branch DDL is transactional: no loss even
                                # if another empty sibling was encountered first.
                                if guard:
                                    with self.assertRaisesRegex(RuntimeError,guard):
                                        command.downgrade(cfg,BASE)
                                else:
                                    with self.assertRaises(RuntimeError):
                                        command.downgrade(cfg,BASE)
                                self.assertEqual({HEAD},self._heads(target))
                                self.assertEqual(combined,self._snapshot(target,combined_columns)[1])
                        finally:
                            target.dispose()
                finally:
                    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
