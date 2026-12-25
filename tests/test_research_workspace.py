import unittest
from uuid import uuid4
from components.models import (Article, ArticleCitation, ResearchSource, ResearchCollection, ResearchWorkspaceItem, ResearchSuggestion, HistoricalEvent)
import test_admin_runtime_routes as fixtures


class ResearchWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp();self.db=self.fx.db;self.client=self.fx.client
        self.url=self.fx._url('researcher.workspace')
        self.source=ResearchSource(title='Синтетический источник',source_type='archive',fingerprint=uuid4().hex)
        self.private=ResearchSource(title='Закрытый источник',source_type='archive',fingerprint=uuid4().hex)
        self.db.add(ArticleCitation(article_id=self.fx.article_id,source=self.source,pages='1'));self.db.add(self.private);self.db.commit()
        self.sid=self.source.id;self.pid=self.private.id
    def tearDown(self):self.fx.tearDown()
    def post(self,**data):return self.client.post(self.url,json=data)
    def test_anonymous_csrf_malformed_and_public_search(self):
        self.assertEqual(400,self.post(action=['create_item']).status_code)
        self.assertEqual(400,self.post(action='create_item',kind={'bad':'note'}).status_code)
        response=self.client.get(self.url,query_string={'find_source':'Синтетический'})
        self.assertEqual([self.sid],[item['id'] for item in response.json['items']])
        self.assertEqual([],self.client.get(self.url,query_string={'find_source':'Закрытый'}).json['items'])
        self.fx.app.config['WTF_CSRF_ENABLED']=True
        try:self.assertEqual(400,self.post(action='create_collection',name='Без CSRF').status_code)
        finally:self.fx.app.config['WTF_CSRF_ENABLED']=False
        with self.client.session_transaction() as session:session.clear()
        self.assertEqual(302,self.client.get(self.url).status_code)
        self.assertEqual(302,self.post(action='create_collection',name='Без входа').status_code)
        self.assertEqual(0,self.db.query(ResearchCollection).count())

    def test_owner_acl_collections_and_revocation(self):
        self.fx._login_as(self.fx.editor_id)
        self.assertEqual(200,self.post(action='create_collection',name='Приватная коллекция').status_code)
        collection=self.db.query(ResearchCollection).one();cid=collection.id
        self.assertEqual(200,self.post(action='create_item',kind='note',title='Личная запись',text='SECRET',collection_id=cid).status_code)
        row=self.db.query(ResearchWorkspaceItem).one();rid=row.id
        self.assertIn(b'SECRET',self.client.get(self.url).data)
        self.assertNotIn(b'admin-live-state-url',self.client.get(self.url).data)
        self.assertNotIn(b'metrika',self.client.get(self.url).data)
        self.assertEqual('private, no-store, max-age=0',self.client.get(self.url).headers['Cache-Control'])
        self.fx._login_as(self.fx.admin_id)
        self.assertNotIn(b'SECRET',self.client.get(self.url).data)
        self.assertEqual(404,self.post(action='delete_item',id=rid,version=1).status_code)
        self.assertEqual(404,self.post(action='create_item',kind='note',title='x',text='y',collection_id=cid).status_code)
        self.fx._login_as(self.fx.editor_id)
        self.assertEqual(409,self.post(action='update_item',id=rid,version=2,title='x',text='z').status_code)
        self.assertEqual(200,self.post(action='delete_collection',id=cid,version=1).status_code)
        row=self.fx._fresh(ResearchWorkspaceItem,rid);self.assertIsNone(row.collection_id);self.assertEqual(2,row.version)
        self.assertEqual(200,self.post(action='create_item',kind='favorite',target_kind='article',target_id=self.fx.article_id,title='Сохранено').status_code)
        self.assertEqual(200,self.post(action='create_item',kind='bibliography',target_kind='source',target_id=self.sid,title='Личная ссылка').status_code)
        self.assertEqual(404,self.post(action='create_item',kind='bibliography',target_kind='source',target_id=self.pid,title='Закрытый').status_code)
        self.db.get(Article,self.fx.article_id).status='draft';self.db.commit()
        self.assertNotIn('Синтетический источник'.encode(),self.client.get(self.url).data)
        self.assertEqual(404,self.client.get(self.url,query_string={'target_kind':'article','target_id':self.fx.article_id}).status_code)
    def test_replay_queries_and_correction_moderation(self):
        self.fx._login_as(self.fx.editor_id)
        self.assertEqual(200,self.post(action='create_item',kind='subscription',title='Фамилия',q='Петров',entity_kind='person').status_code)
        self.assertEqual(200,self.post(action='create_item',kind='query',title='Поиск',q='Храм',year_from=1890,year_to=1900).status_code)
        self.assertIn(b'/search?',self.client.get(self.url).data)
        self.assertEqual(400,self.post(action='create_item',kind='subscription',title='Пусто').status_code)
        data=dict(action='submit_correction',article_id=self.fx.article_id,source_id=self.sid,locator='Л. 1',quote='Свидетельство',fragment='В статье',proposed_text='Уточнение')
        self.assertEqual(200,self.post(**data).status_code);self.assertEqual(200,self.post(**data).status_code)
        row=self.db.query(ResearchSuggestion).one();qid=row.id;self.assertEqual('pending',row.status)
        self.assertEqual(200,self.client.get(self.url).status_code)
        before=self.db.get(Article,self.fx.article_id).content
        review=self.fx._url('admin.article_research_suggestion_review',suggestion_id=qid)
        decision=dict(action='accept',expected_version=1,reason='После сверки передать редактору')
        self.assertEqual(403,self.client.post(review,json=decision).status_code)
        self.fx._login_as(self.fx.admin_id)
        self.assertEqual(200,self.client.post(review,json=decision).status_code)
        row=self.fx._fresh(ResearchSuggestion,qid);self.assertEqual('accepted',row.status);self.assertEqual(2,row.version)
        self.assertEqual(409,self.client.post(review,json=decision).status_code)
        self.assertEqual(before,self.db.get(Article,self.fx.article_id).content);self.assertEqual(0,self.db.query(HistoricalEvent).count())
    def test_self_moderation_and_stale_source(self):
        data=dict(action='submit_correction',article_id=self.fx.article_id,source_id=self.sid,locator='1',quote='Цитата',fragment='Фрагмент',proposed_text='Поправка')
        self.assertEqual(200,self.post(**data).status_code);row=self.db.query(ResearchSuggestion).one()
        url=self.fx._url('admin.article_research_suggestion_review',suggestion_id=row.id)
        self.assertEqual(403,self.client.post(url,json=dict(action='accept',expected_version=1,reason='Сам')).status_code)
        self.assertEqual(404,self.post(**{**data,'source_id':self.pid}).status_code)
        self.fx._login_as(self.fx.editor_id)
        self.assertEqual(200,self.post(**data).status_code);row=self.db.query(ResearchSuggestion).filter_by(submitted_by=self.fx.editor_id).one()
        url=self.fx._url('admin.article_research_suggestion_review',suggestion_id=row.id)
        self.db.get(ResearchSource,self.sid).fingerprint=uuid4().hex;self.db.commit()
        self.fx._login_as(self.fx.admin_id)
        self.assertEqual(409,self.client.post(url,json=dict(action='accept',expected_version=1,reason='Устарело')).status_code)
