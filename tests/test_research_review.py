"""Регрессии единой очереди А01/А02 и неизменности старых материалов."""
import time
import unittest
import json

from sqlalchemy import event, select
from components.models import (Article, ResearchSuggestion, ResearchSource, ArticleCitation,
                               HistoricalAssertion, AssertionDecision, HistoricalAssertionGroup, AssertionEvidence, ArticleRevision)
from services.historical_assertions import create_group, create_assertion, add_evidence, link_alternatives, review_assertion, list_groups, list_decisions
from services.research_review import (register_assertion_question, resolve_question,
                                      get_article_questions, question_stats, ReviewConflict, serialize_questions)
from services.legacy_footnotes import refresh_article_citation_suggestions, process_article
from services.research_extraction import persist_article_suggestions
import test_historical_assertions as fixtures


class ResearchReviewTests(unittest.TestCase):
    setUp = fixtures.HistoricalAssertionsTests.setUp
    tearDown = fixtures.HistoricalAssertionsTests.tearDown
    user = fixtures.HistoricalAssertionsTests.user

    def make_question(self, name="birth", fragment="Дата 1862 или 1863"):
        self.article.content = "<p>Дата 1862 или 1863</p><p>Другая дата 1890 или 1891</p>"
        g = create_group(self.db,self.editor.id,self.entity.id,"birth_date",name)
        a = create_assertion(self.db,self.editor.id,g.id,value_kind="date",
                             date={"date_qualifier":"exact","start_year":1862})
        b = create_assertion(self.db,self.editor.id,g.id,value_kind="date",
                             date={"date_qualifier":"exact","start_year":1863})
        add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="supports")
        add_evidence(self.db,self.editor.id,b.id,source_id=self.second_source.id,character="supports")
        link_alternatives(self.db,self.editor.id,a.id,b.id,"contradiction",question_article_id=self.article.id,
                          fragment=fragment,note="Два противоречащих свидетельства")
        row = self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.assertion_group_id==g.id))
        return g,a,b,row

    def test_two_questions_one_article_and_history(self):
        g,a,b,row=self.make_question()
        _,_,_,other=self.make_question("second","Другая дата 1890 или 1891")
        self.assertFalse(a.is_primary)
        self.assertFalse(b.is_primary)
        original=self.article.content
        original_updated=self.article.updated_at
        self.db.commit()
        self.assertEqual(question_stats(self.db,self.editor.id)["research_articles"],1)
        self.assertEqual(question_stats(self.db,self.editor.id)["research_questions"],2)
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,
            action="accept",reason="Предпочтительно",detail={"assertion_id":a.id})
        self.assertTrue(a.is_primary)
        self.assertEqual(a.status,"unreviewed")
        self.assertFalse(a.is_public)
        self.assertEqual(question_stats(self.db,self.editor.id)["research_questions"],1)
        resolve_question(self.db,self.editor.id,other.id,expected_version=other.version,
            action="keep_conflict",reason="Оставить оба варианта")
        self.assertEqual(question_stats(self.db,self.editor.id)["research_articles"],0)
        self.assertEqual(row.decision_history[0]["reason"],"Предпочтительно")
        self.db.commit()
        self.assertEqual(self.article.content,original)
        self.assertEqual(self.article.updated_at,original_updated)

    def test_declined_deferred_changed_fragment_and_new_evidence(self):
        g,a,b,row=self.make_question()
        identity=row.id
        duplicate=create_assertion(self.db,self.editor.id,g.id,value_kind="date",
                                   date={"date_qualifier":"exact","start_year":1862})
        self.assertEqual(duplicate.id,a.id)
        self.assertEqual(add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="supports").id,
                         a.evidence[0].id)
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="reject",reason="Ошибка")
        self.article.content += "<p>Другой абзац</p>"
        repeated=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                fragment=row.evidence_text,reason="Повтор")
        self.assertEqual(repeated.id,identity)
        self.assertEqual(repeated.status,"rejected")
        add_evidence(self.db,self.editor.id,b.id,source_id=self.source.id,character="refutes",quote="Новые сведения")
        repeated=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                fragment=row.evidence_text,reason="Новый источник")
        self.assertEqual(repeated.status,"pending")
        self.assertEqual(repeated.decision_history[0]["action"],"reject")
        version=repeated.version
        resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="defer",reason="Позже")
        repeated=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                fragment=row.evidence_text,reason="Повтор")
        self.assertEqual(repeated.status,"deferred")
        self.assertEqual(question_stats(self.db,self.editor.id)["research_deferred"],1)
        self.article.content="<p>Фрагмент удалён</p>"
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="reject",reason="Устарело")
        persist_article_suggestions(self.db,self.article)
        self.assertEqual(row.status,"deferred")

    def test_stale_review_and_authorization(self):
        _,a,_,row=self.make_question()
        version=row.version
        with self.assertRaises(PermissionError):
            get_article_questions(self.db,self.other.id,self.article.id)
        with self.assertRaises(PermissionError):
            resolve_question(self.db,self.other.id,row.id,expected_version=version,action="reject",reason="нет")
        resolve_question(self.db,self.admin.id,row.id,expected_version=version,action="accept",reason="Проверено",detail={"assertion_id":a.id})
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="reject",reason="Устаревшее решение")
        self.assertEqual(len(row.decision_history),1)

    def test_legacy_question_accept_without_resaving_and_no_duplicate(self):
        self.article.content="<p>Старая спорная ссылка [12]</p>"
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="citation"))
        self.assertIsNotNone(row)
        original=self.article.content
        self.db.commit()
        version=row.version
        resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="accept",
            reason="Сопоставлено по источнику",detail={"source_id":self.source.id})
        self.assertEqual(row.status,"accepted")
        self.assertEqual(self.article.content,original)
        self.assertEqual(self.db.query(ArticleRevision).filter(ArticleRevision.article_id==self.article.id).count(),2)
        refresh_article_citation_suggestions(self.db,self.article)
        self.assertEqual(question_stats(self.db,self.editor.id)["research_questions"],0)
        self.assertEqual(self.db.query(ResearchSuggestion).count(),1)
        self.assertEqual(self.db.query(ArticleCitation).filter(ArticleCitation.article_id==self.article.id).count(),3)
        self.assertEqual(process_article(self.db,self.article)["review_cases"],0)
        self.assertEqual(self.article.content,original)

    def test_legacy_material_change_rejects_stale_version(self):
        self.article.content="<p>(ВорЕВ, 1900. № 1. Ч. офиц. С. 12)</p>"
        self.db.add(ResearchSource(title="Воронежские епархиальные ведомости",
            publication="Воронежские епархиальные ведомости", publication_year=1900,
            issue="1. Ч. офиц.",source_type="publication",url="https://example.test/1",
            fingerprint="c"*64))
        self.db.flush()
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.query(ResearchSuggestion).one()
        version=row.version
        self.db.add(ResearchSource(title="Воронежские епархиальные ведомости",
            publication="Воронежские епархиальные ведомости",publication_year=1900,
            issue="1. Ч. офиц.",source_type="publication",url="https://example.test/2",
            fingerprint="d"*64))
        self.db.flush()
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.admin.id,row.id,expected_version=version,action="reject",reason="Устарело")
        refresh_article_citation_suggestions(self.db,self.article)
        self.assertEqual(self.db.query(ResearchSuggestion).count(),1)
        self.assertGreater(row.version,version)
        self.assertEqual(row.status,"pending")

    def test_legacy_conflict_reason_change_retains_all_origin_urls(self):
        label="(ВорЕВ, 1900. № 1. Ч. офиц. С. 12)"
        first="https://example.test/one"
        second="https://example.test/two"
        self.article.content=f'<p><a href="{first}">{label}</a></p>'
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.query(ResearchSuggestion).one()
        version=row.version
        self.article.content+=f'<p><a href="{second}">{label}</a></p>'
        refresh_article_citation_suggestions(self.db,self.article)
        self.assertEqual(self.db.query(ResearchSuggestion).count(),1)
        self.assertEqual(json.loads(row.payload_json)["origin_urls"],[first,second])
        self.assertGreater(row.version,version)
        resolve_question(self.db,self.admin.id,row.id,expected_version=row.version,
                         action="reject",reason="Конфликт URL проверен")
        self.assertEqual(row.status,"rejected")


    def test_r01_saved_private_alternative_is_redacted_without_destroying_history(self):
        g,a,b,row=self.make_question()
        private=Article(title="Чужой источник",slug="r01-private",content="<p>Секрет</p>",
                        status="published",author_id=self.other.id)
        self.db.add(private); self.db.flush()
        hidden=create_assertion(self.db,self.admin.id,g.id,value_kind="text",value_text="СЕКРЕТ R01",
                                origin_article_id=private.id,provenance="Закрытая выписка")
        row=register_assertion_question(self.db,self.admin.id,article_id=self.article.id,group_id=g.id,
                                      fragment=row.evidence_text,reason="Новое свидетельство")
        raw=row.payload_json
        private.status="draft"; self.db.flush()
        visible=serialize_questions(self.db,self.editor.id,[row])
        self.assertNotIn("СЕКРЕТ R01",json.dumps(visible,ensure_ascii=False))
        self.assertNotIn("Закрытая выписка",json.dumps(visible,ensure_ascii=False))
        self.assertIn("СЕКРЕТ R01",json.dumps(serialize_questions(self.db,self.admin.id,[row]),ensure_ascii=False))
        self.assertEqual(row.payload_json,raw)
        entries=list_groups(self.db,self.editor.id,self.entity.id)[0].assertions
        self.assertNotIn("СЕКРЕТ R01",[entry.value_text for entry in entries])

    def test_r02_reconsideration_updates_technical_citation(self):
        self.article.content="<p>Старая спорная ссылка [12]</p>"
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="citation"))
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
            reason="Источник А",detail={"source_id":self.source.id,"pages":"7"})
        key=row.decision_history[-1]["detail"]["citation_id"]
        old=self.db.get(ArticleCitation,key)
        uuid=old.citation_key
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="reopen",reason="Пересмотр")
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
            reason="Источник Б",detail={"source_id":self.second_source.id})
        self.assertEqual(old.source_id,self.second_source.id)
        self.assertEqual(old.citation_key,uuid)
        self.assertEqual(old.pages,"7")
        self.assertEqual(self.article.content,"<p>Старая спорная ссылка [12]</p>")

    def test_r03_external_primary_choice_invalidates_open_question(self):
        g,a,b,row=self.make_question()
        version=row.version
        review_assertion(self.db,self.admin.id,b.id,primary=True,argument="Параллельное решение")
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="accept",
                             reason="Устаревший выбор",detail={"assertion_id":a.id})
        self.assertTrue(b.is_primary)

    def test_r04_duplicate_fragment_without_context_is_not_implicitly_bound(self):
        g,a,b,row=self.make_question()
        self.article.content="<p>Первое место: Дата 1862 или 1863</p><p>Второе место: Дата 1862 или 1863</p>"
        with self.assertRaises(ReviewConflict):
            register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                fragment=row.evidence_text,reason="Невозможно однозначно определить место")

    def test_r05_old_primary_history_keeps_own_evidence(self):
        g,a,b,row=self.make_question()
        review_assertion(self.db,self.editor.id,a.id,primary=True,argument="Первый",evidence_ids=[a.evidence[0].id])
        review_assertion(self.db,self.editor.id,b.id,primary=True,argument="Другой",evidence_ids=[b.evidence[0].id])
        before=list_decisions(self.db,self.editor.id,a.id)[-1]
        after=list_decisions(self.db,self.editor.id,b.id)[-1]
        self.assertTrue(before.evidence_snapshot)
        self.assertTrue(all(item["assertion_id"]==a.id for item in before.evidence_snapshot))
        self.assertTrue(all(item["assertion_id"]==b.id for item in after.evidence_snapshot))

    def test_1500_articles_paginated_statistics(self):
        articles=[Article(title="Историческая статья",slug=f"archive-{i}",content="<p>Исходник</p>",
                          author_id=self.editor.id if i%2==0 else self.other.id,
                          status="published",preview_image="preview.png") for i in range(1500)]
        self.db.add_all(articles)
        self.db.flush()
        self.db.add_all([ResearchSuggestion(article_id=article.id,suggestion_type="citation",
            target_key="bracket",payload_json="{}",evidence_text="[1]",fingerprint=f"{i:064x}",
            extractor_version="legacy-footnotes-v1",content_hash="a"*64,status="deferred" if i%3==0 else "pending")
            for i,article in enumerate(articles)])
        # Дополнительные вопросы тех же статей, включая различные наборы доказательств.
        groups=[HistoricalAssertionGroup(entity_id=self.entity.id,assertion_type="name",fact_key=f"perf-{i}") for i in range(20)]
        self.db.add_all(groups)
        self.db.flush()
        variants=[HistoricalAssertion(group_id=g.id,value_kind="text",value_text="Вариант") for g in groups]
        self.db.add_all(variants)
        self.db.flush()
        self.db.add_all([AssertionEvidence(assertion_id=a.id,source_id=self.source.id,character="context")
                         for i,a in enumerate(variants) for _ in range(i%5+1)])
        self.db.add_all([ResearchSuggestion(article_id=article.id,suggestion_type="assertion" if i<20 else "citation",
            assertion_group_id=groups[i].id if i<20 else None,
            target_key="bracket",payload_json="{}",evidence_text="[2]",fingerprint=f"{i+2000:064x}",
            extractor_version="legacy-footnotes-v1",content_hash="a"*64,status="pending")
            for i,article in enumerate(articles[:100])])
        self.db.commit()
        editor_id=self.editor.id
        statements=[]
        def listener(*args):
            statements.append(args[2])
        event.listen(self.engine,"before_cursor_execute",listener)
        try:
            start=time.perf_counter()
            stats=question_stats(self.db,editor_id)
            page=Article._research_problematic(self.db,editor_id,0,50,None,None)
            end=time.perf_counter()
            self.assertEqual(stats["research_articles"],750)
            self.assertEqual(stats["research_questions"],800)
            self.assertEqual(len(page),50)
            self.assertTrue(all(x.author_id==editor_id for x in page))
            self.assertLessEqual(len(statements),4)
            self.assertTrue(all("articles.content" not in q for q in statements))
            print(f"А02.1_QUEUE_PROFILE articles=1500 questions=1600 SQL={len(statements)} ms={(end-start)*1000:.2f} page={len(page)}")
        finally:
            event.remove(self.engine,"before_cursor_execute",listener)
