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
from a025_acceptance_fixtures import seed_legacy_archive_page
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
                        page = seed_legacy_archive_page(db, *ids, locator='21',position=1,stream=BytesIO(data))
                        page_id = page.id
                        db.commit()
                    command.upgrade(cfg, 'head')
                    barrier = Barrier(2)
                    def enqueue(_):
                        with factory() as db:
                            barrier.wait(timeout=10)
                            result = request_ocr(db,*ids,page_id,1,profile='grc')
                            db.commit()
                            return result
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        self.assertEqual([False,True], sorted(pool.map(enqueue,range(2))))
                    started, release = Event(), Event()
                    def recognize(raw, profile):
                        self.assertEqual(data,raw)
                        self.assertEqual('grc', profile)
                        started.set()
                        self.assertTrue(release.wait(10))
                        return 'мѣсто','fixture', {'profile':'grc','model_sha256':{'grc':'0'*64},'engine_version':'fixture','model_release':'fixture'}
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
                        self.assertEqual('grc',db.get(ArchiveOCR,(page_id,1)).ocr_profile)
                        self.assertEqual({'grc':'0'*64},db.get(ArchiveOCR,(page_id,1)).model_provenance['model_sha256'])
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
                        page=seed_legacy_archive_page(db,*ids,locator='21',position=1,stream=BytesIO(data));pid=page.id
                        another=seed_legacy_archive_page(db,*ids,locator='22',position=2,stream=BytesIO(data));other=another.id
                        db.execute(sa.text("INSERT INTO archive_ocr(page_id,revision,scan_sha256,status,attempts,error_code,created_at,review_version) "
                            "VALUES (:id,1,:digest,'failed',1,'engine_failed',:now,0)"),
                            dict(id=pid,digest=page.sha256,now=datetime.utcnow()))
                        db.commit()
                    command.upgrade(cfg,'head')
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1))
                        self.assertEqual(('failed','engine_failed',1,1,None,None),(job.status,job.error_code,job.attempts,job.queue_generation,job.raw_text,job.engine))
                        self.assertIsNone(job.ocr_profile)
                        self.assertIsNone(job.model_provenance)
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
                        self.assertTrue(process_one(factory,lambda raw, profile: ('', 'fixture', None)))
                        with factory() as db:
                            self.assertTrue(review_ocr(db,*ids,pid,1,'мѣсто',manual=True,expected_generation=2,reason='Сверено'));db.commit()
                    with factory() as db:
                        job=db.get(ArchiveOCR,(pid,1))
                        self.assertTrue(job.manual_transcription)
                        self.assertEqual((None,None,'engine_failed',1),(job.raw_text,job.engine,job.error_code,job.review_version))
                        self.assertEqual('мѣсто',db.get(ArchiveOCRReview,(pid,1,1)).text)
                        self.assertTrue(request_ocr(db,*ids,other,1));db.commit()
                    started,release=Event(),Event()
                    def late(raw, profile):
                        started.set();self.assertTrue(release.wait(10));return 'Опоздавший результат','fixture', None
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future=pool.submit(process_one,factory,late)
                        try:
                            self.assertTrue(started.wait(10))
                            with factory() as db:
                                job=db.get(ArchiveOCR,(other,1),with_for_update=True)
                                job.attempts=3;job.lease_until=datetime.utcnow()-timedelta(seconds=1);db.commit()
                            self.assertFalse(process_one(factory,lambda raw, profile: ('unexpected','fixture', None)))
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

    def test_language_profiles_migrate_legacy_results_and_preserve_raw_unicode(self):
        self.assertEqual('vrn_history_integration', config.DB_NAME)
        self.assertIn(config.DB_HOST, ('localhost', '127.0.0.1', '::1'))
        name = 'vrn_ocr_profiles_' + uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, 'DB_NAME', name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                factory = sessionmaker(target)
                try:
                    cfg = Config('alembic.ini')
                    command.upgrade(cfg, 'a082_r01_live_maps')
                    raw = 'Ѳеодоръ · Ἐν ἀρχῇ · б҃ъ'
                    with factory() as db:
                        actor = User.create_user(db,'ocr-profiles','profiles@example.test','synthetic-password',role='admin')
                        source = ResearchSource(title='Синтетический многоязычный архив',source_type='archive',fingerprint=uuid4().hex)
                        db.add(source);db.flush();ids = actor.id, source.id
                        pages = [seed_legacy_archive_page(db,*ids,locator=str(i),position=i,stream=BytesIO(sample_scan()))
                                 for i in range(1,4)]
                        completed, pending, manual = [page.id for page in pages]
                        db.execute(sa.text("INSERT INTO archive_ocr(page_id,revision,scan_sha256,status,attempts,created_at,"
                            "engine,raw_text,reviewed_text,normalized_text,review_version,reviewed_at,reviewed_by) "
                            "VALUES (:id,1,:digest,'reviewed',1,:now,'tesseract/rus',:raw,:raw,:raw,1,:now,:actor)"),
                            dict(id=completed,digest=pages[0].sha256,now=datetime.utcnow(),raw=raw,actor=actor.id))
                        db.execute(sa.text("INSERT INTO archive_ocr_reviews(page_id,revision,review_version,text,reason,reviewed_at,reviewed_by,reviewer_name) "
                            "VALUES (:id,1,1,:raw,'Старое подтверждение',:now,:actor,'ocr-profiles')"),
                            dict(id=completed,raw=raw,now=datetime.utcnow(),actor=actor.id))
                        db.execute(sa.text("INSERT INTO archive_ocr(page_id,revision,scan_sha256,status,attempts,created_at,review_version) "
                            "VALUES (:id,1,:digest,'queued',0,:now,0)"),
                            dict(id=pending,digest=pages[1].sha256,now=datetime.utcnow()))
                        db.commit()
                    command.upgrade(cfg, 'head')
                    with factory() as db:
                        old = db.get(ArchiveOCR,(completed,1))
                        self.assertEqual((raw,raw,'tesseract/rus',None,None),
                                         (old.raw_text,old.reviewed_text,old.engine,old.ocr_profile,old.model_provenance))
                        self.assertEqual(raw,db.get(ArchiveOCRReview,(completed,1,1)).text)
                        self.assertIsNone(db.get(ArchiveOCR,(pending,1)).ocr_profile)
                        self.assertTrue(request_ocr(db,*ids,manual,1,profile='old-slavonic'));db.commit()
                    provenance = {'profile':'lat','model_sha256':{'lat':'0'*64},'engine_version':'fixture','model_release':'fixture'}
                    def checked(data, profile):
                        self.assertEqual('lat',profile)
                        return 'Ἐν ἀρχῇ', 'fixture', provenance
                    with patch.dict(os.environ, {'ARCHIVE_OCR_LANGUAGE':'lat'}):
                        self.assertTrue(process_one(factory,checked))
                    self.assertTrue(process_one(factory))
                    with factory() as db:
                        job = db.get(ArchiveOCR,(pending,1))
                        self.assertEqual(('recognized','lat',provenance),(job.status,job.ocr_profile,job.model_provenance))
                        job = db.get(ArchiveOCR,(manual,1))
                        self.assertEqual(('failed','old-slavonic','profile_unsupported',None),
                                         (job.status,job.ocr_profile,job.error_code,job.model_provenance))
                        self.assertTrue(review_ocr(db,*ids,manual,1,'б҃ъ ѣ ѧ',manual=True,
                                                   expected_generation=1,reason='Сверено по оригиналу'))
                        db.commit()
                        self.assertEqual('б҃ъ ѣ ѧ',db.get(ArchiveOCRReview,(manual,1,1)).text)
                        self.assertFalse(db.get(ArchivePage,manual).is_public)
                    with self.assertRaisesRegex(RuntimeError,'Откат утратит профиль'):
                        command.downgrade(cfg,'a082_r01_live_maps')
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
