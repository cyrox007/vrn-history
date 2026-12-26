"""Real PostgreSQL: ownership constraint, migration and concurrent moderator decision."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from unittest.mock import patch
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from database import engine
from setting import config
from components.models import (User,Article,ArticleCitation,ResearchSource,ResearchCollection,
    ResearchWorkspaceItem,ResearchSuggestion)
from services.research_workspace import item_command,collection_command,submit_correction
from services.research_review import resolve_question,ReviewConflict


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION')=='1','requires isolated PostgreSQL')
class ResearchWorkspacePostgresTests(unittest.TestCase):
    def test_owner_constraint_migration_and_review_race(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME);self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_a10_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool);factory=sessionmaker(target);cfg=Config('alembic.ini')
                try:
                    command.upgrade(cfg,'a082_r01_live_maps');command.upgrade(cfg,'a10_research_workspace')
                    with target.connect() as conn:self.assertEqual(('a10_research_workspace',),MigrationContext.configure(conn).get_current_heads())
                    command.upgrade(cfg,'head')
                    command.downgrade(cfg,'a082_r01_live_maps');command.upgrade(cfg,'head')
                    with factory() as db:
                        author=User.create_user(db,'author-a10','author-a10@example.test','synthetic-password',role='editor')
                        admin=User.create_user(db,'admin-a10','admin-a10@example.test','synthetic-password',role='admin')
                        second=User.create_user(db,'admin-a10-two','admin-a10-two@example.test','synthetic-password',role='admin')
                        article=Article(title='Синтетический текст',slug='a10-fixture',status='published',content='<p>Текст</p>',author_id=author.id)
                        source=ResearchSource(source_type='archive',title='Синтетика',fingerprint=uuid4().hex)
                        db.add(ArticleCitation(article=article,source=source,pages='1'));db.flush();ids=(author.id,admin.id,second.id,article.id,source.id);db.commit()
                        collection_command(db,ids[0],dict(action='create_collection',name='Личная коллекция'));db.commit()
                        collection=db.query(ResearchCollection).one();cid=collection.id
                        item_command(db,ids[0],dict(action='create_item',kind='note',title='Личная запись',text='Текст',collection_id=cid));db.commit()
                        db.add(ResearchWorkspaceItem(owner_id=ids[1],collection_id=cid,kind='note',title='Чужая',text='Текст'))
                        with self.assertRaises(sa.exc.IntegrityError):db.commit()
                        db.rollback()
                        row=submit_correction(db,ids[0],dict(article_id=ids[3],source_id=ids[4],locator='1',quote='Цитата',fragment='Текст',proposed_text='Уточнение'));qid=row.id;db.commit()
                    def review(actor):
                        with factory() as db:
                            try:resolve_question(db,actor,qid,expected_version=1,action='accept',reason='На редакционную проверку');db.commit();return 'accepted'
                            except ReviewConflict:db.rollback();return 'conflict'
                    with ThreadPoolExecutor(max_workers=2) as pool:self.assertCountEqual(['accepted','conflict'],pool.map(review,ids[1:3]))
                    with factory() as db:
                        row=db.get(ResearchSuggestion,qid);self.assertEqual(2,row.version);self.assertEqual(1,len(row.decision_history))
                        self.assertEqual('<p>Текст</p>',db.get(Article,ids[3]).content)
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,'a082_r01_live_maps')
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
