"""Миграция A06.1 без изменения прежнего текста и гонки двух администраторов."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker

from components.models import ArchiveOCR, ArchiveOCRReview, ArchiveOCRFragment, ArchivePage, ResearchSource, User
from database import engine
from services.archive_ocr import review_ocr
from services.archive_ocr_fragments import save_fragment
from a025_acceptance_fixtures import seed_legacy_archive_page
from setting import config
from test_archive_ocr import sample_scan


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION') == '1', 'requires isolated PostgreSQL')
class ArchiveOCRFragmentsPostgresTests(unittest.TestCase):
    def test_migrate_existing_review_and_concurrent_changes(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME)
        self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_ocr_fragments_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                factory=sessionmaker(target)
                try:
                    cfg=Config('alembic.ini');command.upgrade(cfg,'a061_archive_ocr')
                    raw=sample_scan();old='Ѳеодоръ\r\nмѣсто';now=datetime(2026,1,2,3,4,5)
                    with factory() as db:
                        actor=User.create_user(db,'ocr-a062','ocr-a062@example.test','synthetic-password',role='admin')
                        source=ResearchSource(title='Синтетический архив',source_type='archive',fingerprint=uuid4().hex);db.add(source);db.flush()
                        ids=actor.id,source.id;page=seed_legacy_archive_page(db,*ids,locator='21',position=1,stream=BytesIO(raw));pid=page.id
                        db.execute(sa.text("""INSERT INTO archive_ocr(page_id,revision,scan_sha256,status,attempts,created_at,reviewed_at,reviewed_by,raw_text,reviewed_text,normalized_text)
                        VALUES (:pid,1,:digest,'reviewed',1,:now,:now,:actor,'raw result',:old,'феодор место')"""),
                            dict(pid=pid,digest=sha256(raw).hexdigest(),now=now,actor=actor.id,old=old));db.commit()
                    command.upgrade(cfg,'head')
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1));review=db.get(ArchiveOCRReview,(pid,1,1))
                        self.assertEqual((1,old,'raw result',now),(job.review_version,job.reviewed_text,job.raw_text,job.reviewed_at))
                        self.assertEqual((old,ids[0],now,None),(review.text,review.reviewed_by,review.reviewed_at,review.reviewer_name))
                        self.assertEqual(raw,db.get(ArchivePage,pid).scan_data)
                    barrier=Barrier(2)
                    def revise(n):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            try:
                                result=review_ocr(db,*ids,pid,1,f'мѣсто {n}',expected_version=1,reason='Синтетическая правка');db.commit();return result
                            except ValueError:
                                db.rollback();return False
                    with ThreadPoolExecutor(max_workers=2) as workers:self.assertEqual([False,True],sorted(workers.map(revise,range(2))))
                    barrier=Barrier(2)
                    def select_fragment(_):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            result=save_fragment(db,*ids,pid,1,2,x=1,y=1,width=5,height=4,quote='мѣсто');db.commit();return result
                    with ThreadPoolExecutor(max_workers=2) as workers:self.assertEqual([False,True],sorted(workers.map(select_fragment,range(2))))
                    with factory() as db:
                        self.assertEqual(2,db.query(ArchiveOCRReview).count());self.assertEqual(1,db.query(ArchiveOCRFragment).count());self.assertEqual(old,db.get(ArchiveOCRReview,(pid,1,1)).text)
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,'a061_archive_ocr')
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
