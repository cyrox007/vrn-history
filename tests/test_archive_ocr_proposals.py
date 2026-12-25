"""Закрытая научная очередь OCR: точная привязка, ACL, решения без фактов."""
from io import BytesIO
from uuid import uuid4
import unittest
from unittest.mock import patch

from sqlalchemy import inspect, select
from components.models import (ArchiveOCRFragment, ArchivePage, Article, ArticleCitation, ArticleRevision,
    HistoricalEntity, HistoricalAssertion, HistoricalRelation, HistoricalEvent, ResearchSource, ResearchSuggestion, UserActivity)
from services.archive_ocr import request_ocr, process_one, review_ocr
from services.archive_ocr_fragments import save_fragment
from services.archive_ocr_proposals import register_ocr_question
from services.archive_pages import add_page, change_page_visibility, replace_page_scan
from services.research_review import resolve_question, question_stats, get_article_questions, ReviewConflict, serialize_questions
from services.research_extraction import persist_article_suggestions
import test_admin_runtime_routes as fixtures
from test_archive_ocr import sample_scan


MARKER='PRIVATE-OCR-ТЕСТ-НЕ-ПУБЛИКОВАТЬ'
EXCERPT='Упоминание церковного служителя'


class ArchiveOCRProposalTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AdminRuntimeRouteTests();self.fixture.setUpClass();self.fixture.setUp()
        self.db=self.fixture.db;self.client=self.fixture.client
        self.admin=self.fixture.admin_id;self.editor=self.fixture.editor_id;self.article_id=self.fixture.article_id
        article=self.db.get(Article,self.article_id);article.author_id=self.editor;article.category.slug='ocr-proposal-fixture';
        article.content=f'<p>{EXCERPT} в приходе.</p><p>Другой абзац.</p>'
        source=ResearchSource(title='Синтетическая ведомость',source_type='archive',fingerprint=uuid4().hex)
        self.db.add(source);self.db.flush();self.source_id=source.id
        citation=ArticleCitation(article=article,source=source,pages='21');wrong=ArticleCitation(article=article,source=source,pages='22')
        entity=HistoricalEntity(kind='person',canonical_name='Синтетический служитель',slug=uuid4().hex)
        self.db.add_all([citation,wrong,entity]);self.db.flush();self.citation_id=citation.id;self.wrong_id=wrong.id;self.entity_id=entity.id
        page=add_page(self.db,self.admin,self.source_id,locator='21',position=1,stream=BytesIO(sample_scan()))
        self.page_id=page.id;self.db.commit()
        request_ocr(self.db,self.admin,self.source_id,self.page_id,1);self.db.commit()
        process_one(self.fixture.Session,lambda raw, profile: (MARKER,'fixture', None))
        review_ocr(self.db,self.admin,self.source_id,self.page_id,1,MARKER);self.db.commit()
        save_fragment(self.db,self.admin,self.source_id,self.page_id,1,1,x=0,y=0,width=20,height=20,quote=MARKER);self.db.commit()
        self.fragment_id=self.db.query(ArchiveOCRFragment).one().id
        self.url=self.fixture._url('admin.archive_ocr_proposal',source_id=self.source_id,page_id=self.page_id,fragment_id=self.fragment_id)
        self.queue=self.fixture._url('admin.article_research_suggestions')

    def tearDown(self): self.fixture.tearDown()

    def snapshot(self):
        self.db.expire_all();article=self.db.get(Article,self.article_id);entity=self.db.get(HistoricalEntity,self.entity_id)
        return (article.content,article.updated_at,article.status,tuple((c.id,c.pages,c.quote,c.note,c.source_id) for c in article.citations),
                entity.canonical_name,entity.updated_at,*(self.db.query(m).count() for m in (HistoricalAssertion,HistoricalRelation,HistoricalEvent,ArticleRevision)))

    def register(self,**changes):
        row,created=register_ocr_question(self.db,self.admin,**{'source_id':self.source_id,'page_id':self.page_id,
             'fragment_id':self.fragment_id,'citation_id':self.citation_id,'entity_id':self.entity_id,
             'excerpt':EXCERPT,'reason':'Сопоставление исследователем',**changes})
        self.db.commit();return row,created

    def review(self,row,action,version=None):
        result=resolve_question(self.db,self.admin,row.id,expected_version=row.version if version is None else version,
            action=action,reason='Проверено исследователем');self.db.commit();return result

    def api(self,row,action,**kw):
        row_id=inspect(row).identity[0]
        fresh=self.db.get(ResearchSuggestion,row_id,populate_existing=True)
        return self.client.post(self.fixture._url('admin.article_research_suggestion_review',suggestion_id=row_id),
            json={'action':action,'expected_version':fresh.version,'reason':'Обоснование решения',**kw})

    def test_exact_article_choice_and_decision_does_not_change_facts_or_publication(self):
        before=self.snapshot()
        page=self.client.get(self.url)
        self.assertEqual(200,page.status_code)
        self.assertIn(f'citation_id={self.citation_id}'.encode(),page.data)
        self.assertNotIn(f'citation_id={self.wrong_id}'.encode(),page.data)
        self.assertIn(MARKER.encode(),page.data);self.assertIn('no-store',page.headers['Cache-Control'])
        selected=self.client.get(self.url,query_string={'citation_id':self.citation_id})
        self.assertEqual(200,selected.status_code);self.assertIn('Синтетический служитель'.encode(),selected.data)
        data={'citation_id':self.citation_id,'entity_id':self.entity_id,'excerpt':EXCERPT,'reason':'Проверяемое предположение'}
        self.assertEqual(302,self.client.post(self.url,data=data).status_code)
        self.assertEqual(302,self.client.post(self.url,data=data).status_code)
        row=self.db.query(ResearchSuggestion).filter_by(suggestion_type='ocr_entity').one()
        self.assertEqual(self.fragment_id,row.ocr_fragment_id);self.assertEqual(EXCERPT,row.evidence_text)
        self.assertNotIn(MARKER,row.payload_json)
        self.assertEqual(1,self.db.query(UserActivity).filter_by(action='archive.ocr.suggestion.create').count())
        listing=self.client.get(self.queue,query_string={'article_id':self.article_id})
        self.assertEqual(1,listing.json['total']);self.assertEqual(MARKER,listing.json['suggestions'][0]['ocr_quote'])
        self.assertEqual(0,self.client.get(self.queue,query_string={'article_id':self.article_id,'legacy':1}).json['total'])
        self.assertEqual(400,self.api(row,'accept',detail={'assertion_id':1}).status_code)
        self.assertEqual(200,self.api(row,'accept').status_code)
        self.db.expire_all();row=self.db.get(ResearchSuggestion,row.id)
        self.assertEqual('accepted',row.status);self.assertEqual('accept',row.decision_history[-1]['action'])
        self.assertEqual(before,self.snapshot())
        self.assertEqual(1,self.db.query(UserActivity).filter_by(action='archive.ocr.suggestion.accept').count())
        self.assertEqual(0,self.db.query(UserActivity).filter_by(action='research.suggestion.review').count())
        self.review(row,'reopen');self.review(row,'reject')
        again,created=self.register(reason='Другое пояснение');self.assertFalse(created);self.assertEqual('rejected',again.status)
        self.assertEqual(before,self.snapshot())

    def test_editor_own_article_has_no_ocr_queue_counts_export_or_direct_access(self):
        row,_=self.register()
        self.fixture._login_as(self.editor)
        self.assertEqual(0,question_stats(self.db,self.editor)['research_questions'])
        self.assertEqual([],get_article_questions(self.db,self.editor,self.article_id))
        with self.assertRaises(PermissionError):serialize_questions(self.db,self.editor,[row])
        response=self.client.get(self.queue,query_string={'article_id':self.article_id})
        self.assertEqual(200,response.status_code);self.assertEqual(0,response.json['total']);self.assertNotIn(MARKER.encode(),response.data)
        self.assertEqual(404,self.api(row,'accept').status_code)
        locate=self.client.post(self.queue,json={'mode':'locate','article_id':self.article_id,'question_id':row.id,'content':f'<p>{EXCERPT}</p>'})
        self.assertEqual(403,locate.status_code)
        self.assertNotEqual(200,self.client.get(self.url).status_code)
        refresh=self.client.post(self.fixture._url('admin.article_research_suggestions_refresh',article_id=self.article_id))
        self.assertEqual(200,refresh.status_code);self.assertNotIn(MARKER.encode(),refresh.data)
        self.assertEqual('pending',self.db.get(ResearchSuggestion,row.id,populate_existing=True).status)
        article=self.db.get(Article,self.article_id)
        public=self.fixture._url('public.article_detail',article_slug=article.slug)
        public_result=self.client.get(public,follow_redirects=True);self.assertEqual(200,public_result.status_code);self.assertNotIn(MARKER.encode(),public_result.data)
        for kind in ('cite.bib','sources.ris'):
            export=self.fixture._url('public.article_export',article_slug=article.slug,kind=kind)
            result=self.client.get(export,follow_redirects=True);self.assertEqual(200,result.status_code);self.assertNotIn(MARKER.encode(),result.data)

    def test_stale_after_revision_change_and_temporary_lock_not_stale(self):
        row,_=self.register();v=row.version
        with patch('services.archive_ocr_proposals._verify',side_effect=ReviewConflict('Временная блокировка')):
            with self.assertRaises(ReviewConflict):self.review(row,'check')
        self.db.rollback();self.assertEqual('pending',row.status);self.assertEqual(v,row.version)
        review_ocr(self.db,self.admin,self.source_id,self.page_id,1,'Другой проверенный текст',expected_version=1,reason='Уточнение');self.db.commit()
        self.assertEqual(409,self.api(row,'accept').status_code)
        self.assertEqual(200,self.api(row,'check').status_code)
        self.db.expire_all();row=self.db.get(ResearchSuggestion,inspect(row).identity[0])
        self.assertEqual('stale',row.status);self.assertEqual('check',row.decision_history[-1]['action'])
        resolved=self.client.get(self.queue,query_string={'article_id':self.article_id,'status':'resolved'})
        self.assertEqual('stale',resolved.json['suggestions'][0]['status'])
        self.assertEqual(0,self.client.get(self.queue,query_string={'article_id':self.article_id}).json['total'])

    def test_revocation_exact_citation_article_context_and_candidate_validation(self):
        for wrong in ({'citation_id':self.wrong_id},{'entity_id':self.entity_id+999},{'excerpt':'Не в статье'}):
            with self.assertRaises(ReviewConflict):self.register(**wrong)
            self.db.rollback()
        article=self.db.get(Article,self.article_id)
        article.content=f'<p>{EXCERPT}</p><p>{EXCERPT}</p>';self.db.commit()
        with self.assertRaises(ReviewConflict):self.register()
        self.db.rollback()
        # Identical adjacent blocks have distinct neighbouring context; explicit occurrence is required.
        row,_=self.register(occurrence=0)
        citation=self.db.get(ArticleCitation,self.citation_id);citation.pages='22';self.db.commit()
        self.assertEqual('stale',self.review(row,'check').status)
        self.assertEqual(1,self.db.query(ResearchSuggestion).filter_by(suggestion_type='ocr_entity').count())

    def test_manual_transcription_can_propose_existing_entity_without_writing_facts(self):
        replace_page_scan(self.db,self.admin,self.source_id,self.page_id,expected_revision=1,
                          reason='Замена',stream=BytesIO(sample_scan('blue')));self.db.commit()
        self.assertTrue(request_ocr(self.db,self.admin,self.source_id,self.page_id,2));self.db.commit()
        self.assertTrue(process_one(self.fixture.Session,lambda raw, profile: ('','fixture', None)))
        self.assertTrue(review_ocr(self.db,self.admin,self.source_id,self.page_id,2,MARKER,
                                   manual=True,expected_generation=1,reason='Сопоставлено с оригиналом'));self.db.commit()
        self.assertTrue(save_fragment(self.db,self.admin,self.source_id,self.page_id,2,1,x=0,y=0,width=20,height=20,quote=MARKER));self.db.commit()
        self.fragment_id=self.db.query(ArchiveOCRFragment).filter_by(revision=2).one().id
        before=self.snapshot();row,created=self.register()
        self.assertTrue(created);self.assertEqual('accepted',self.review(row,'accept').status)
        self.assertEqual(before,self.snapshot())

    def test_withdraw_or_replace_original_stales_old_candidate(self):
        change_page_visibility(self.db,self.admin,self.source_id,self.page_id,public=True,expected_revision=1);self.db.commit()
        old,_=self.register();self.review(old,'accept')
        change_page_visibility(self.db,self.admin,self.source_id,self.page_id,public=False,expected_revision=1);self.db.commit()
        self.assertEqual('stale',self.review(old,'check').status)
        new,created=self.register();self.assertTrue(created);self.assertNotEqual(old.id,new.id)
        replace_page_scan(self.db,self.admin,self.source_id,self.page_id,expected_revision=1,reason='Замена',stream=BytesIO(sample_scan('blue')));self.db.commit()
        self.assertEqual('stale',self.review(new,'check').status)
        self.assertEqual(2,self.db.query(ResearchSuggestion).filter_by(suggestion_type='ocr_entity').count())
