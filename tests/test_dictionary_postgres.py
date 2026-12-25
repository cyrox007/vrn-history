"""A07 real PostgreSQL: migration and concurrent editorial decisions on synthetic data."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker
from components.models import Article, ArticleCitation, ResearchSource, DictionaryEntry, DictionaryLink, User, UserActivity
from database import engine
from services.dictionary import save_entry,citation_token,confirm_link,occurrence_choices,public_entry
from services.research_review import ReviewConflict
from setting import config


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION')=='1','requires isolated PostgreSQL')
class DictionaryPostgresTests(unittest.TestCase):
    def test_existing_article_migration_and_concurrent_labels(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME)
        self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_dictionary_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            self.exercise(name)
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))

    def exercise(self,name):
        with patch.object(config,'DB_NAME',name):
            target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
            factory=sessionmaker(target)
            try:
                cfg=Config('alembic.ini');command.upgrade(cfg,'a063_ocr_suggestions')
                original='<p>Точный синтетический термин.</p>'
                with factory() as db:
                    admin=User.create_user(db,'dictionary-admin','admin@example.test','synthetic-password',role='admin')
                    editor=User.create_user(db,'dictionary-editor','editor@example.test','synthetic-password',role='editor')
                    article=Article(title='Старая статья',slug='fixture',content=original,status='published',author_id=editor.id)
                    evidence=Article(title='Справочная статья',slug='reference',content='<p>Синтетика</p>',status='published',author_id=admin.id)
                    source=ResearchSource(title='Синтетический архив',source_type='archive',fingerprint=uuid4().hex)
                    citation=ArticleCitation(source=source,article=evidence,pages='21')
                    db.add_all([article,citation]);db.flush();ids=(admin.id,editor.id,article.id,evidence.id,citation.id);db.commit()
                command.upgrade(cfg,'head')
                command.downgrade(cfg,'a063_ocr_suggestions');command.upgrade(cfg,'head')
                admin,editor,article,evidence,citation=ids
                with factory() as db:
                    self.assertEqual(original,db.get(Article,article).content)
                    c=db.get(ArticleCitation,citation);token=citation_token(c,c.article,c.source)
                    term,_=save_entry(db,admin,term='Термин',kind='term',definition='Синтетическое значение',citation_id=citation,expected_citation_token=token)
                    alternative,_=save_entry(db,admin,term='Термин',kind='term',definition='Другое значение',citation_id=citation,expected_citation_token=token)
                    third,_=save_entry(db,admin,term='Термин',kind='term',definition='Третье значение',citation_id=citation,expected_citation_token=token)
                    db.commit();term_id,alt_id,third_id=term.id,alternative.id,third.id
                    key=occurrence_choices(db,db.get(User,editor),article,'термин')[0]['key']
                barrier=Barrier(2)
                def command_link(entry_id,version):
                    with factory() as db:
                        barrier.wait(timeout=10)
                        try:
                            row,changed=confirm_link(db,editor,article,entry_id=entry_id,entry_version=1,surface='термин',
                                                     locator_key=key,expected_version=version)
                            db.commit();return changed
                        except ReviewConflict:
                            db.rollback();return False
                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertEqual([False,True],sorted(workers.map(lambda _:command_link(term_id,0),range(2))))
                with factory() as db:
                    self.assertEqual(1,db.query(DictionaryLink).count())
                    self.assertEqual(1,db.query(UserActivity).filter_by(action='dictionary.link.confirm').count())
                barrier=Barrier(2)
                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertEqual([False,True],sorted(workers.map(lambda chosen:command_link(chosen,1),[alt_id,third_id])))
                with factory() as db:
                    self.assertEqual(2,db.query(DictionaryLink).one().version)
                    self.assertEqual(2,db.query(UserActivity).filter_by(action='dictionary.link.confirm').count())
                    self.assertEqual(original,db.get(Article,article).content)
                with factory() as blocker,factory() as db:
                    blocker.get(ArticleCitation,citation,with_for_update=True)
                    with self.assertRaises(ReviewConflict):
                        confirm_link(db,editor,article,entry_id=term_id,entry_version=1,surface='термин',locator_key=key,expected_version=2)
                    db.rollback();self.assertEqual(2,db.query(DictionaryLink).one().version);blocker.rollback()
                with factory() as db:
                    db.get(Article,evidence).status='draft';db.commit()
                    self.assertIsNone(public_entry(db,term_id))
                    self.assertEqual(original,db.get(Article,article).content)
                with self.assertRaises(RuntimeError):command.downgrade(cfg,'a063_ocr_suggestions')
            finally:target.dispose()
