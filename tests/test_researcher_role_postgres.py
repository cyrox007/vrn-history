"""Actual PostgreSQL migration and lossless downgrade guard, isolated fixture."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
import sqlalchemy as sa
from sqlalchemy.orm import Session

from components.models import User, Article, ResearchWorkspaceItem
from database import engine
from setting import config
from services.research_workspace import item_command


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class ResearcherRolePostgresTests(unittest.TestCase):
    def test_upgrade_explicit_role_and_refuse_lossy_downgrade(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, ("localhost", "127.0.0.1", "::1"))
        name = "vrn_a10_role_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                cfg = Config("alembic.ini")
                try:
                    command.upgrade(cfg, "a10_research_workspace")
                    with Session(target) as db:
                        admin = User.create_user(db,"role-admin","role-admin@example.test","synthetic-password",role="admin")
                        editor = User.create_user(db,"role-editor","role-editor@example.test","synthetic-password",role="editor")
                        legacy = User(username="role-unassigned",email="role-unassigned@example.test",hash_password="fixture",
                                      role=None,user_data={"_u016_legacy_role":"researcher"})
                        db.add(legacy)
                        db.flush()
                        db.add(Article(title="История автора",slug="role-author",content="Исходный текст",
                                       author_id=editor.id,status="published"))
                        ids = (admin.id, editor.id, legacy.id)
                        db.commit()
                    def snapshot():
                        with target.connect() as conn:
                            return conn.execute(sa.text("SELECT id,role,user_data,session_version,hash_password FROM users ORDER BY id")).all()
                    before = snapshot()
                    command.upgrade(cfg, "a10_researcher_role")
                    with target.connect() as conn:
                        self.assertEqual(("a10_researcher_role",), MigrationContext.configure(conn).get_current_heads())
                        self.assertEqual(10, next(c["type"].length for c in sa.inspect(conn).get_columns("users") if c["name"]=="role"))
                    self.assertEqual(before, snapshot())
                    command.downgrade(cfg, "a10_research_workspace")
                    self.assertEqual(before, snapshot())
                    command.upgrade(cfg, "a10_researcher_role")
                    with Session(target) as db:
                        User.update_account(db, ids[0], ids[1], "role-editor","role-editor@example.test","researcher")
                        item_command(db, ids[1], dict(action="create_item",kind="note",title="Личная",text="Запись"))
                        db.commit()
                    with self.assertRaises(sa.exc.IntegrityError):
                        with target.begin() as conn:
                            conn.execute(sa.text("UPDATE users SET role='guest' WHERE id=:id"),{"id":ids[2]})
                    after = snapshot()
                    with self.assertRaisesRegex(RuntimeError, "Откат роли исследователя"):
                        command.downgrade(cfg, "a10_research_workspace")
                    self.assertEqual(after, snapshot())
                    with Session(target) as db:
                        self.assertEqual("researcher", db.get(User, ids[1]).role)
                        self.assertEqual(1, db.get(User, ids[1]).session_version)
                        self.assertEqual(ids[1], db.query(Article).one().author_id)
                        self.assertEqual("Запись", db.query(ResearchWorkspaceItem).one().text)
                        self.assertIsNone(db.get(User, ids[2]).role)
                    with target.connect() as conn:
                        self.assertEqual(("a10_researcher_role",), MigrationContext.configure(conn).get_current_heads())
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
