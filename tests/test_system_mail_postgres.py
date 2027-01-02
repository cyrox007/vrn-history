"""Real PostgreSQL: linear upgrade, no credentials column, guarded downgrade."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy.orm import Session

from components.models import SystemMailSettings
from database import engine
from setting import config


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION') == '1', 'requires isolated PostgreSQL')
class SystemMailPostgresTests(unittest.TestCase):
    def test_existing_database_upgrade_pristine_rollback_and_changed_guard(self):
        self.assertEqual(config.DB_NAME,'vrn_history_integration')
        self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_system_mail_'+uuid4().hex;target=None
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);cfg=Config('alembic.ini')
                command.upgrade(cfg,'a19_social_links')
                with target.connect() as conn:
                    old=conn.execute(sa.text('SELECT * FROM social_links')).all()
                    self.assertNotIn('system_mail_settings',sa.inspect(conn).get_table_names())
                command.upgrade(cfg,'head')
                with target.connect() as conn:
                    self.assertEqual(('a20_system_mail_settings',),MigrationContext.configure(conn).get_current_heads())
                    self.assertEqual(old,conn.execute(sa.text('SELECT * FROM social_links')).all())
                    self.assertEqual({c['name'] for c in sa.inspect(conn).get_columns('system_mail_settings')},
                                     {'id','revision','enabled','host','port','security','sender','last_test_at'})
                with Session(target) as db:
                    row=db.get(SystemMailSettings,1);self.assertEqual((row.revision,row.enabled,row.host,row.port,row.security,row.sender),(0,False,'',465,'ssl',''))
                command.downgrade(cfg,'a19_social_links');command.upgrade(cfg,'head')
                with Session(target) as db:
                    row=db.get(SystemMailSettings,1);row.revision=1;row.host='smtp.example.test';row.sender='sender@example.test';db.commit()
                with self.assertRaisesRegex(RuntimeError,'Откат утратит системную конфигурацию'):
                    command.downgrade(cfg,'a19_social_links')
                with target.connect() as conn:self.assertEqual(('a20_system_mail_settings',),MigrationContext.configure(conn).get_current_heads())
                with Session(target) as db:self.assertEqual(db.get(SystemMailSettings,1).host,'smtp.example.test')
        finally:
            if target is not None:target.dispose()
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
