"""New settings migration preserves defaults and refuses to discard edits."""
import importlib.util
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from components.models.social_links import DEFAULT_TELEGRAM, DEFAULT_VK


class SocialLinksMigrationTests(unittest.TestCase):
    def test_upgrade_defaults_and_downgrade_guard(self):
        spec = importlib.util.spec_from_file_location("social_migration", Path(__file__).resolve().parents[1] / "alembic/versions/a19_social_links.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                vals = conn.execute(text("SELECT telegram_url, vk_url FROM social_links")).one()
                self.assertEqual(tuple(vals), (DEFAULT_TELEGRAM, DEFAULT_VK))
                conn.execute(text("UPDATE social_links SET telegram_url=''"))
                with self.assertRaisesRegex(RuntimeError, "Откат утратит"):
                    migration.downgrade()
                self.assertEqual(conn.scalar(text("SELECT telegram_url FROM social_links")), "")
                conn.execute(text("UPDATE social_links SET telegram_url=:value"), {"value": DEFAULT_TELEGRAM})
                migration.downgrade()
                migration.upgrade()
                self.assertEqual(conn.scalar(text("SELECT vk_url FROM social_links")), DEFAULT_VK)
        finally:
            engine.dispose()
