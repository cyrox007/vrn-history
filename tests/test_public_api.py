"""A11 contract, published projection and widget isolation on real Flask routes."""
from datetime import date
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from components.models import (Article, ArticleProfile, ArchivePage, HistoricalEntity, HistoricalAssertion, AssertionEvidence)
import test_public_historical_assertions as facts
import test_admin_runtime_routes as admin_routes
from test_parish_history import seed
from test_historical_service_routes import add_event
from services.historical_calendar import calendar_day
from services import public_api


class PublicApiTests(unittest.TestCase):
    def setUp(self):
        self.fx=facts.PublicHistoricalAssertionsTests();self.fx.setUpClass();self.fx.setUp();self.addCleanup(self.fx.doCleanups)
        self.db=self.fx.db;self.fixture=self.fx.fixture;self.client=self.fixture.client
        # All tests except the explicit quota case use a fresh independent local quota.
        self.quota=patch('views.public.api_v1._quota',return_value=True);self.quota.start();self.addCleanup(self.quota.stop)
    def get(self,path,**kwargs):return self.fixture._get(path,**kwargs)
    def data(self,path,**kwargs):
        response=self.get(path,**kwargs);self.assertEqual(200,response.status_code,response.data[:200]);self.assertEqual('v1',response.json['version']);return response.json['data']
    def test_public_lists_pagination_and_no_account_data(self):
        first=self.data('/api/v1/publications?limit=1');self.assertEqual(1,len(first['items']));self.assertTrue(first['next_url'])
        next_path=urlsplit(first['next_url']);second=self.data(next_path.path+'?'+next_path.query)
        self.assertNotEqual(first['items'][0]['id'],second['items'][0]['id'])
        self.assertNotIn('Черновик',str(self.data('/api/v1/publications')))
        self.assertEqual(404,self.get('/api/v1/publications/'+self.fixture.draft.slug).status_code)
        row=self.data('/api/v1/publications/'+self.fixture.article.slug)
        self.assertIn('Подробная биография',row['summary']);self.assertNotIn('author@example',str(row))
        self.assertTrue(row['publication']['url'].startswith(self.fixture.base_url))
        for path in ('/api/v1/publications?limit=51','/api/v1/publications?limit=0','/api/v1/publications?after_id=-1','/api/v1/publications?limit=1&limit=2','/api/v1/publications?bad=1','/api/v1/calendar?date=1900-02-29','/api/v1/calendar?style=wrong'):
            self.assertEqual(400,self.get(path).status_code,path)
        self.assertEqual(404,self.get('/api/v1/people/missing').status_code)
        self.db.get(Article,self.fixture.article.id).status='draft';self.db.commit()
        self.assertEqual(404,self.get('/api/v1/publications/'+self.fixture.article.slug).status_code)
    def test_biography_live_proofs_and_draft_derived_name(self):
        self.fx._assertion('Публичное подтверждение')
        self.fx._assertion('Закрытая версия',public=False)
        self.fx._assertion('Неподтверждённое',character='context')
        linked=self.fx._entity(self.fx._article('draft'),'ЗАКРЫТОЕ-ИМЯ')
        public=self.fx._article();public.title='Разрешённое название';self.db.add(ArticleProfile(article=public,entity=linked,kind='person'))
        self.fx._assertion('Закрытый запасной текст',kind='entity',value_entity_id=linked.id)
        self.db.commit()
        path='/api/v1/people/'+self.fx.entity.slug
        data=self.data(path);body=str(data)
        self.assertIn('Публичное подтверждение',body);self.assertIn('Разрешённое название',body)
        for secret in ('Закрытая версия','Неподтверждённое','ЗАКРЫТАЯ-ЦИТАТА','СЛУЖЕБНАЯ-ПОМЕТА','ЗАКРЫТОЕ-ИМЯ','Закрытый запасной текст'):
            self.assertNotIn(secret,body)
        self.assertEqual('Разрешённое название',self.data('/api/v1/people/'+linked.slug)['entity']['name'])
        primary=self.db.get(Article,linked.primary_article_id);primary.title='Первичный открытый паспорт';primary.status='published';self.db.commit()
        self.assertEqual('Первичный открытый паспорт',self.data('/api/v1/people/'+linked.slug)['entity']['name'])
        self.db.get(Article,linked.primary_article_id).status='draft';self.db.commit()
        self.assertEqual('Разрешённое название',self.data('/api/v1/people/'+linked.slug)['entity']['name'])
        self.db.get(Article,self.fixture.orphan.id).status='draft';self.db.commit()
        self.assertEqual([],self.data(path)['assertions'])
        self.db.get(Article,public.id).status='draft';self.db.commit();self.assertEqual(404,self.get('/api/v1/people/'+linked.slug).status_code)
    def test_calendar_reuses_verified_projection_and_withdrawal(self):
        self.fx._assertion(None,group=self.fx._group(kind='ordination'),kind='date',date_qualifier='exact',start_year=1900,start_month=1,start_day=1,calendar_style='julian')
        self.db.commit()
        path='/api/v1/calendar?date=2026-01-13&style=gregorian'
        data=self.data(path);self.assertEqual('1900-01-13',data['entries'][0]['new_style']);self.assertEqual(126,data['entries'][0]['anniversary'])
        self.assertEqual(data,self.data('/api/v1/calendar?date=2025-12-31&style=julian'))
        self.db.get(Article,self.fixture.orphan.id).status='draft';self.db.commit();self.assertEqual([],self.data(path)['entries'])
    def test_widget_isolated_headers_and_quota(self):
        path='/widgets/v1/people/'+self.fx.entity.slug
        response=self.get(path);self.assertEqual(200,response.status_code,response.data[:200]);self.assertNotIn('X-Frame-Options',response.headers)
        self.assertIn("default-src 'none'",response.headers['Content-Security-Policy']);self.assertEqual('no-store',response.headers['Cache-Control'])
        soup=BeautifulSoup(response.data,'html.parser');self.assertEqual([],soup.select('script,form,iframe'));self.assertNotIn('metrika',response.get_data(as_text=True))
        normal=self.get('/api/v1/people');self.assertEqual('DENY',normal.headers['X-Frame-Options']);self.assertEqual('*',normal.headers['Access-Control-Allow-Origin']);self.assertNotIn('Access-Control-Allow-Credentials',normal.headers)
        self.assertEqual('DENY',self.get('/widgets/v1/people/not-found').headers['X-Frame-Options'])
        self.assertEqual('DENY',self.get('/').headers['X-Frame-Options'])
        self.quota.stop()
        with patch('views.public.api_v1.CLIENT_LIMIT',2),patch('views.public.api_v1.time',return_value=23456789):
            self.assertEqual(200,self.get('/api/v1/people').status_code);self.assertEqual(200,self.get('/widgets/v1/people').status_code)
            limited=self.get('/api/v1/calendar');self.assertEqual(429,limited.status_code);self.assertEqual('60',limited.headers['Retry-After'])
        with patch('views.public.api_v1._quota',side_effect=RuntimeError('outage')):self.assertEqual(503,self.get('/api/v1/people').status_code)


class PublicApiParishTests(unittest.TestCase):
    def setUp(self):
        self.fx=admin_routes.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp();self.db=self.fx.db;self.client=self.fx.client
        self.ids=seed(self.db,self.fx.admin,self.fx.article);self.db.commit()
        self.path='/api/v1/churches/'+self.ids['slug']
        self.quota=patch('views.public.api_v1._quota',return_value=True);self.quota.start()
    def tearDown(self):self.quota.stop();self.fx.tearDown()
    def data(self,path):
        response=self.client.get(self.path+path);self.assertEqual(200,response.status_code,response.data[:200]);return response.json['data']
    def test_roster_and_exact_photo_revocation(self):
        # Reuse actual scientific creation/confirmation with the rector role.
        from services.parish_history import add_parish_variant
        from services.historical_assertions import create_group,review_assertion
        def variant(kind,title,year=1901,**extra):
            actor=self.db.get(type(self.fx.admin),self.fx.admin_id);article=self.db.get(Article,self.ids['article'])
            group=create_group(self.db,actor.id,self.ids['church'],'parish_history',title)
            row=add_parish_variant(self.db,actor,article,group,dict(event_type=kind,title=title,description='Учебная запись',article_citation_id=self.ids['citation'],date=dict(date_qualifier='exact',start_year=year),**extra))
            review_assertion(self.db,actor.id,row.id,status='confirmed',public=True,primary=False,argument='Проверено',revision_reason='Проверено',evidence_ids=[e.id for e in row.evidence]);self.db.commit();return row.id
        variant('parish_appointment','Настоятель назначен',person_id=self.ids['person'],role='rector')
        variant('parish_service','Служение',person_id=self.ids['person'],role='rector')
        photo_id=variant('parish_photo','Фото')
        self.assertEqual(400,self.client.get(self.path+'/rectors').status_code)
        rectors=self.data('/rectors?year=1901')['items'];self.assertEqual(1,len(rectors));self.assertEqual(['Служение'],[e['title'] for e in rectors[0]['evidence']]);self.assertEqual([],self.data('/rectors?year=1902')['items'])
        photo=self.data('/photos')['items'][0];self.assertIn('revision=1',photo['image_url']);self.assertIn('sha=',photo['image_url'])
        url=urlsplit(photo['image_url']);self.assertEqual(200,self.client.get(url.path+'?'+url.query).status_code)
        self.db.get(ArchivePage,self.ids['page']).is_public=False;self.db.commit();self.assertEqual([],self.data('/photos')['items']);self.assertEqual(404,self.client.get(url.path+'?'+url.query).status_code)
        self.db.get(ArchivePage,self.ids['page']).is_public=True;self.db.commit();self.assertEqual(1,len(self.data('/photos')['items']))
        self.db.get(HistoricalAssertion,photo_id).is_public=False;self.db.commit();self.assertEqual([],self.data('/photos')['items'])
        self.db.get(Article,self.ids['article']).status='draft';self.db.commit();self.assertEqual(404,self.client.get(self.path+'/history').status_code)
