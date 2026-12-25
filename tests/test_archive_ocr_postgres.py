"""Конкурентные OCR-задания на отдельной лабораторной БД."""
import os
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

from components.models import ArchiveOCR, ArchivePage, ResearchSource, User, UserActivity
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
