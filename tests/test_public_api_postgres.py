"""A11 real PostgreSQL and Redis: generation cache, revocation and shared quota."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import scoped_session, sessionmaker
from app import create_app
from database import engine
from setting import config
from components.models import Article,HistoricalAssertion,HistoricalAssertionGroup
from test_historical_calendar_postgres import calendar_fixture
from services.public_historical_assertions import compare_public_entity_assertions
from utils.content_cache import redis_client


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION')=='1','requires isolated PostgreSQL and Redis')
class PublicApiPostgresTests(unittest.TestCase):
    def test_hot_cache_withdrawal_scientific_bounds_and_shared_quota(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME);self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_a11_'+uuid4().hex;prefix='a11-test:'+uuid4().hex+':'
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(text(f'CREATE DATABASE "{name}"'))
        target=None
        try:
            with patch.object(config,'DB_NAME',name):
                target=create_engine(config.database_url());factory=sessionmaker(target);scoped=scoped_session(factory)
                command.upgrade(Config('alembic.ini'),'head')
                app=create_app();app.config.update(TESTING=True,CACHE_KEY_PREFIX=prefix,CONTENT_CACHE_ENABLED=True,CACHE_TYPE='RedisCache')
                with factory() as db:
                    suffix,article,entity,citation_article,claim=calendar_fixture(db);fact=claim('ordination',1900,1,1)
                    article_id=article.id;source_article_id=citation_article.id;slug=entity.slug;entity_id=entity.id;fact_id=fact.id;db.commit()
                with patch('components.decorators.db.db_session',scoped):
                    def get(path,ip='127.0.0.1'):
                        with app.test_client() as client:
                            return client.get(path,base_url=app.config['PUBLIC_BASE_URL'],environ_overrides={'REMOTE_ADDR':ip})
                    self.assertTrue(config.redis.ping())
                    publications=get('/api/v1/publications');self.assertEqual(200,publications.status_code)
                    self.assertEqual(2,len(publications.json['data']['items']))
                    self.assertEqual(1,len(get('/api/v1/people').json['data']['items']))
                    self.assertTrue(list(redis_client.scan_iter(prefix+'public-data:*')))
                    self.assertEqual(publications.json,get('/api/v1/publications').json)
                    detail='/api/v1/people/'+slug
                    self.assertEqual(1,len(get(detail).json['data']['assertions']))
                    self.assertEqual(1,len(get('/api/v1/calendar?date=2026-01-13').json['data']['entries']))
                    with factory() as db:
                        # No article re-save: scientific endpoints do not depend
                        # on cached metadata generation for evidence withdrawal.
                        db.get(HistoricalAssertion,fact_id).is_public=False;db.commit()
                    self.assertEqual([],get(detail).json['data']['assertions'])
                    self.assertEqual([],get('/api/v1/calendar?date=2026-01-13').json['data']['entries'])
                    with factory() as db:
                        db.get(HistoricalAssertion,fact_id).is_public=True;db.commit()
                        db.get(Article,source_article_id).status='draft';db.commit()
                    self.assertEqual([],get(detail).json['data']['assertions'])
                    self.assertEqual(1,len(get('/api/v1/publications').json['data']['items']))
                    with factory() as db:
                        db.get(Article,source_article_id).status='published';db.commit()
                        group=HistoricalAssertionGroup(entity_id=entity_id,assertion_type='other',fact_key='bound test')
                        db.add(group);db.flush()
                        db.add_all([HistoricalAssertion(group_id=group.id,value_kind='text',value_text='Synthetic',is_public=True,status='confirmed',origin_article_id=article_id) for _ in range(305)])
                        db.commit()
                    data=get(detail).json['data'];self.assertTrue(data['assertions_incomplete']);self.assertEqual([],data['assertions'])
                    # The shared bounded projection must keep the API's incomplete
                    # response and the stricter search comparison limit distinct.
                    with factory() as db:
                        with self.assertRaisesRegex(ValueError,'Слишком много научных версий'):
                            compare_public_entity_assertions(db,entity_id)
                    with factory() as db:
                        db.get(Article,article_id).status='draft';db.commit()
                    self.assertEqual(404,get(detail).status_code);self.assertEqual([],get('/api/v1/people').json['data']['items'])
                    # Shared atomic per-client quota across simultaneous JSON
                    # and widget clients; no raw IP or query in Redis keys.
                    with patch('views.public.api_v1.CLIENT_LIMIT',3),patch('views.public.api_v1.GLOBAL_LIMIT',100),patch('views.public.api_v1.time',return_value=23456789):
                        paths=['/api/v1/publications','/widgets/v1/people']*4
                        with ThreadPoolExecutor(max_workers=4) as pool:
                            codes=list(pool.map(lambda p:get(p,'127.0.0.2').status_code,paths))
                        self.assertEqual(3,codes.count(200));self.assertEqual(5,codes.count(429))
                        self.assertEqual(200,get('/api/v1/publications','127.0.0.3').status_code)
                        self.assertFalse(any(b'127.0.0.2' in k for k in config.redis.scan_iter(prefix+'api-v1:*')))
                    scoped.remove()
        finally:
            if target is not None:target.dispose()
            for k in config.redis.scan_iter(prefix+'*'):config.redis.delete(k)
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
