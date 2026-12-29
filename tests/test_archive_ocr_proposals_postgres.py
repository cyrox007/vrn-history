"""Изолированная PostgreSQL: миграция и атомарная конкурентная очередь OCR."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker

from components.models import (ArchiveOCRFragment, Article, ArticleCitation, HistoricalAssertion,
    HistoricalEntity, HistoricalEvent, HistoricalRelation, ResearchSource, ResearchSuggestion, User, UserActivity)
from database import engine
from services.archive_ocr import request_ocr, process_one, review_ocr
from services.archive_ocr_fragments import save_fragment
from services.archive_ocr_proposals import register_ocr_question
from a025_acceptance_fixtures import seed_legacy_archive_page
from services.research_review import ReviewConflict,resolve_question
from setting import config
from test_archive_ocr import sample_scan


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION') == '1', 'requires isolated PostgreSQL')
class ArchiveOCRProposalPostgresTests(unittest.TestCase):
    def test_migration_and_concurrent_create_review(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME)
        self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_ocr_proposals_'+uuid4().hex
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            self.exercise(name)
        finally:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))

    def exercise(self,name):
        with patch.object(config,'DB_NAME',name):
            target=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
            factory=sessionmaker(target)
            try:
                cfg=Config('alembic.ini');command.upgrade(cfg,'a062_archive_ocr_fragments')
                with factory() as db:
                    actor=User.create_user(db,'ocr-a063','ocr-a063@example.test','synthetic-password',role='admin')
                    article=Article(title='Тест OCR',slug='ocr',author_id=actor.id,status='published',content='<p>Точный отрывок статьи</p>')
                    source=ResearchSource(title='Синтетический архив',source_type='archive',fingerprint=uuid4().hex)
                    entity=HistoricalEntity(kind='person',canonical_name='Тестовая персона',slug='fixture')
                    citation=ArticleCitation(source=source,article=article,pages='21')
                    db.add_all([citation,entity]);db.flush()
                    page=seed_legacy_archive_page(db,actor.id,source.id,locator='21',position=1,stream=BytesIO(sample_scan()))
                    ids=actor.id,article.id,source.id,page.id,citation.id,entity.id
                    db.commit()
                command.upgrade(cfg,'head')
                actor,article,source,page,citation,entity=ids
                with factory() as db:
                    request_ocr(db,actor,source,page,1);db.commit()
                self.assertTrue(process_one(factory,lambda raw, profile: ('Закрытый тест','fixture', None)))
                with factory() as db:
                    review_ocr(db,actor,source,page,1,'Закрытый тест');db.commit()
                    save_fragment(db,actor,source,page,1,1,x=0,y=0,width=20,height=20,quote='Закрытый тест');db.commit()
                    fragment=db.query(ArchiveOCRFragment).one().id
                    before=tuple(db.query(model).count() for model in (HistoricalAssertion,HistoricalRelation,HistoricalEvent,ArticleCitation))
                barrier=Barrier(2)
                def create(_):
                    with factory() as db:
                        barrier.wait(timeout=10)
                        row,created=register_ocr_question(db,actor,source_id=source,page_id=page,fragment_id=fragment,
                            citation_id=citation,entity_id=entity,excerpt='Точный отрывок статьи',reason='Точно')
                        db.commit();return created
                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertEqual([False,True],sorted(workers.map(create,range(2))))
                with factory() as db:
                    row=db.query(ResearchSuggestion).filter_by(suggestion_type='ocr_entity').one()
                    candidate=row.id;self.assertEqual(1,row.version)
                with factory() as blocker,factory() as db:
                    blocker.get(ArticleCitation,citation,with_for_update=True)
                    with self.assertRaises(ReviewConflict):
                        resolve_question(db,actor,candidate,expected_version=1,action='check',reason='Проверка')
                    db.rollback();self.assertEqual('pending',db.get(ResearchSuggestion,candidate).status)
                    blocker.rollback()
                barrier=Barrier(2)
                def resolve(_):
                    with factory() as db:
                        barrier.wait(timeout=10)
                        try:
                            resolve_question(db,actor,candidate,expected_version=1,action='accept',reason='Проверка')
                            db.commit();return True
                        except ReviewConflict:
                            db.rollback();return False
                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertEqual([False,True],sorted(workers.map(resolve,range(2))))
                with factory() as db:
                    self.assertEqual('accepted',db.get(ResearchSuggestion,candidate).status)
                    self.assertEqual(before,tuple(db.query(model).count() for model in (HistoricalAssertion,HistoricalRelation,HistoricalEvent,ArticleCitation)))
                    self.assertEqual(1,db.query(UserActivity).filter_by(action='archive.ocr.suggestion.create').count())
                    self.assertEqual(1,db.query(UserActivity).filter_by(action='archive.ocr.suggestion.accept').count())
                with self.assertRaises(RuntimeError):command.downgrade(cfg,'a062_archive_ocr_fragments')
            finally:target.dispose()
