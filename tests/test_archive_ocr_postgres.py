"""Конкурентные OCR-задания на отдельной лабораторной БД."""
import os
from datetime import datetime, timedelta
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker

from components.models import ArchiveOCR, ArchiveOCRReview, ArchivePage, ResearchSource, User, UserActivity
from database import engine
from services.archive_ocr import request_ocr, process_one, review_ocr
from services.archive_pages import add_page
from setting import config
from test_archive_ocr import sample_scan


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION') == '1', 'requires isolated PostgreSQL')
class ArchiveOCRPostgresTests(unittest.TestCase):
    def test_migration_queue_concurrency_and_one_review(self):
        self.assertEqual('vrn_history_integration', config.DB_NAME)
        self.assertIn(config.DB_HOST, ('localhost','127.0.0.1','::1'))
        name = 'vrn_ocr_' + uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, 'DB_NAME', name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                factory = sessionmaker(target)
                try:
                    cfg = Config('alembic.ini')
                    command.upgrade(cfg, 'a05_parish_events')
                    data = sample_scan()
                    with factory() as db:
                        actor = User.create_user(db,'ocr-admin','ocr@example.test','synthetic-password',role='admin')
                        source = ResearchSource(title='Синтетический скан',source_type='archive',fingerprint=uuid4().hex)
                        db.add(source)
                        db.flush()
                        ids = actor.id, source.id
                        page = add_page(db, *ids, locator='21',position=1,stream=BytesIO(data))
                        page_id = page.id
                        db.commit()
                    command.upgrade(cfg, 'head')
                    barrier = Barrier(2)
                    def enqueue(_):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            result = request_ocr(db,*ids,page_id,1)
                            db.commit()
                            return result
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        self.assertEqual([False,True], sorted(pool.map(enqueue,range(2))))
                    started, release = Event(), Event()
                    def recognize(raw):
                        self.assertEqual(data,raw)
                        started.set()
                        self.assertTrue(release.wait(10))
                        return 'мѣсто','fixture'
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(process_one,factory,recognize)
                        try:
                            self.assertTrue(started.wait(10))
                            self.assertFalse(process_one(factory,recognize))
                        finally:
                            release.set()
                        self.assertTrue(future.result(timeout=10))
                    with factory() as db:
                        self.assertEqual('recognized',db.get(ArchiveOCR,(page_id,1)).status)
                        self.assertEqual(1,db.query(UserActivity).filter_by(action='archive.ocr.queue').count())
                        self.assertEqual(data,db.get(ArchivePage,page_id).scan_data)
                        self.assertTrue(review_ocr(db,*ids,page_id,1,'мѣсто'))
                        db.commit()
                        self.assertEqual('место', db.get(ArchiveOCR,(page_id,1)).normalized_text)
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg,'a05_parish_events')
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))

    def test_manual_migration_retry_race_and_late_worker_cannot_overwrite(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME)
        self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_ocr_manual_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                factory=sessionmaker(target)
                try:
                    cfg=Config('alembic.ini');command.upgrade(cfg,'a063_ocr_suggestions')
                    data=sample_scan()
                    with factory() as db:
                        actor=User.create_user(db,'ocr-manual','manual@example.test','synthetic-password',role='admin')
                        source=ResearchSource(title='Синтетический скан',source_type='archive',fingerprint=uuid4().hex)
                        db.add(source);db.flush();ids=actor.id,source.id
                        page=add_page(db,*ids,locator='21',position=1,stream=BytesIO(data));pid=page.id
                        another=add_page(db,*ids,locator='22',position=2,stream=BytesIO(data));other=another.id
                        db.execute(sa.text("INSERT INTO archive_ocr(page_id,revision,scan_sha256,status,attempts,error_code,created_at,review_version) "
                            "VALUES (:id,1,:digest,'failed',1,'engine_failed',:now,0)"),
                            dict(id=pid,digest=page.sha256,now=datetime.utcnow()))
                        db.commit()
                    command.upgrade(cfg,'head')
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1))
                        self.assertEqual(('failed','engine_failed',1,1,None,None),(job.status,job.error_code,job.attempts,job.queue_generation,job.raw_text,job.engine))
                    # Reversible with old results: no manual provenance silently lost.
                    command.downgrade(cfg,'a063_ocr_suggestions')
                    command.upgrade(cfg,'head')
                    barrier=Barrier(2)
                    def action(manual):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            try:
                                result=review_ocr(db,*ids,pid,1,'мѣсто',manual=True,expected_generation=1,reason='Сверено') if manual else request_ocr(db,*ids,pid,1,expected_generation=1)
                                db.commit();return result
                            except ValueError:
                                db.rollback();return False
                    with ThreadPoolExecutor(max_workers=2) as workers:
                        self.assertEqual([False,True],sorted(workers.map(action,(True,False))))
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1));retry_won=job.status=='queued'
                        self.assertIn(job.status,('queued','reviewed'))
                    if retry_won:
                        self.assertTrue(process_one(factory,lambda raw:('', 'fixture')))
                        with factory() as db:
                            self.assertTrue(review_ocr(db,*ids,pid,1,'мѣсто',manual=True,expected_generation=2,reason='Сверено'));db.commit()
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1))
                        self.assertTrue(job.manual_transcription)
                        self.assertEqual((None,None,'engine_failed',1),(job.raw_text,job.engine,job.error_code,job.review_version))
                        self.assertEqual('мѣсто',db.get(ArchiveOCRReview,(pid,1,1)).text)
                        self.assertTrue(request_ocr(db,*ids,other,1));db.commit()
                    started,release=Event(),Event()
                    def late(raw):
                        started.set();self.assertTrue(release.wait(10));return 'Опоздавший результат','fixture'
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future=pool.submit(process_one,factory,late)
                        try:
                            self.assertTrue(started.wait(10))
                            with factory() as db:
                                job=db.get(ArchiveOCR,(other,1),with_for_update=True)
                                job.attempts=3;job.lease_until=datetime.utcnow()-timedelta(seconds=1);db.commit()
                            self.assertFalse(process_one(factory,lambda raw:('unexpected','fixture')))
                            with factory() as db:
                                self.assertEqual('lease_expired',db.get(ArchiveOCR,(other,1)).error_code)
                                self.assertTrue(review_ocr(db,*ids,other,1,'Проверено вручную',manual=True,expected_generation=1,reason='Сверено'));db.commit()
                        finally:release.set()
                        self.assertFalse(future.result(timeout=10))
                    with factory() as db:
                        job=db.get(ArchiveOCR,(other,1))
                        self.assertEqual(('reviewed',None,None,'lease_expired','Проверено вручную'),
                                         (job.status,job.raw_text,job.engine,job.error_code,job.reviewed_text))
                        self.assertEqual(2,db.query(UserActivity).filter_by(action='archive.ocr.review').count())
                        self.assertEqual(2,db.query(ArchiveOCRReview).count())
                    with self.assertRaises(RuntimeError):command.downgrade(cfg,'a063_ocr_suggestions')
                finally:target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
