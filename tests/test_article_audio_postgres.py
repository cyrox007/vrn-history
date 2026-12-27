"""A15 real PostgreSQL locking, migration and before/after-slice binding."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from threading import Barrier
from unittest import TestCase,skipUnless
from unittest.mock import patch
from uuid import uuid4
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from components.models import Article,ArticleNarration,User,UserActivity
from database import engine
from services.article_audio import AudioConflict,binding,decide,public_media,public_media_slice,upload
from setting import config
from test_article_audio import synthetic_wav,file


@skipUnless(os.getenv('RUN_SERVICE_INTEGRATION')=='1','requires isolated real PostgreSQL')
class ArticleAudioPostgresTests(TestCase):
    def test_revision_lock_quota_rollback_and_stale_slice(self):
        self.assertEqual(config.DB_NAME,'vrn_history_integration');self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_a15_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool,hide_parameters=True);factory=sessionmaker(target);cfg=Config('alembic.ini')
                try:
                    command.upgrade(cfg,'a083_map_calibration');command.upgrade(cfg,'a15_article_audio')
                    command.downgrade(cfg,'a083_map_calibration');command.upgrade(cfg,'a15_article_audio')
                    with target.connect() as conn:self.assertEqual(MigrationContext.configure(conn).get_current_heads(),('a15_article_audio',))
                    with factory() as db:
                        owner=User.create_user(db,'a15-owner','a15-owner@example.test','synthetic-password',role='editor')
                        admin=User.create_user(db,'a15-admin','a15-admin@example.test','synthetic-password',role='admin')
                        a=Article(title='Тест чтения',slug='a15-pg-fixture',content='<p>Точный текст</p>',status='published',author_id=owner.id)
                        other=Article(title='Другая статья',slug='a15-pg-other',content='<p>Другой текст</p>',status='published',author_id=owner.id)
                        db.add_all([a,other]);db.commit();oid,aid,article_id,other_id=owner.id,admin.id,a.id,other.id;digest=binding(a);other_digest=binding(other)
                    sample=synthetic_wav();start=Barrier(2)
                    def concurrent_upload():
                        with factory() as db:
                            start.wait(timeout=5)
                            try:
                                row=upload(db,oid,article_id,expected_digest=digest,expected_pending=0,rights_confirmed=True,file=file(sample));db.commit();return ('ok',row.id)
                            except AudioConflict:db.rollback();return ('conflict',None)
                    with ThreadPoolExecutor(max_workers=2) as pool:out=list(pool.map(lambda _:concurrent_upload(),range(2)))
                    self.assertEqual(sorted(x[0] for x in out),['conflict','ok']);first=next(x[1] for x in out if x[0]=='ok')
                    # No duplicate blob or audit on stale competing upload.
                    with factory() as db:
                        self.assertEqual(db.query(ArticleNarration).count(),1)
                        self.assertEqual(db.query(UserActivity).filter_by(action='article.audio.upload').count(),1)
                        decide(db,aid,article_id,first,operation='approve',expected_state='pending',expected_digest=digest,confirmed=True);db.commit()
                        self.assertEqual(public_media_slice(db,'a15-pg-fixture',public_media(db,'a15-pg-fixture',first),5,16),sample[5:21])
                    with factory() as db,patch.object(config,'ARTICLE_AUDIO_LIBRARY_BYTES',len(sample)):
                        with self.assertRaises(ValueError):upload(db,oid,other_id,expected_digest=other_digest,expected_pending=0,rights_confirmed=True,file=file(sample))
                        db.rollback()
                    with factory() as db:
                        candidate=upload(db,oid,article_id,expected_digest=digest,expected_pending=0,rights_confirmed=True,file=file(sample));db.commit();cid=candidate.id
                        decide(db,aid,article_id,cid,operation='approve',expected_state='pending',expected_digest=digest,confirmed=True)
                        db.rollback()  # Approved original and pending copy survive rollback unchanged.
                        self.assertEqual(db.get(ArticleNarration,first).state,'published');self.assertEqual(db.get(ArticleNarration,first).audio_data,sample)
                        self.assertEqual(db.get(ArticleNarration,cid).state,'pending');self.assertEqual(db.get(ArticleNarration,cid).audio_data,sample)
                    with factory() as reader,factory() as writer:
                        initial=public_media(reader,'a15-pg-fixture',first);self.assertIsNotNone(initial)
                        article=writer.get(Article,article_id);article.content='<p>Новая редакция</p>';article.updated_at=datetime.utcnow();writer.commit()
                        # Read committed GET cannot mix an old metadata check with a new byte response.
                        self.assertIsNone(public_media_slice(reader,'a15-pg-fixture',initial,0,20))
                    with factory() as db:
                        self.assertIsNone(public_media(db,'a15-pg-fixture',first))
                        with self.assertRaises(AudioConflict):decide(db,aid,article_id,cid,operation='approve',expected_state='pending',expected_digest=digest,confirmed=True)
                        db.rollback();current=db.get(Article,article_id);fresh=binding(current)
                        replacement=upload(db,oid,article_id,expected_digest=fresh,expected_pending=cid,rights_confirmed=True,file=file(sample));db.commit();rid=replacement.id
                        decide(db,aid,article_id,rid,operation='approve',expected_state='pending',expected_digest=fresh,confirmed=True);db.commit()
                        self.assertIsNone(db.get(ArticleNarration,first).audio_data);self.assertIsNone(db.get(ArticleNarration,cid).audio_data)
                        self.assertEqual(public_media_slice(db,'a15-pg-fixture',public_media(db,'a15-pg-fixture',rid),0,len(sample)),sample)
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,'a083_map_calibration')
                    with factory() as db:self.assertIsNotNone(db.get(ArticleNarration,rid))
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
