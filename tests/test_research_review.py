"""Регрессии единой очереди А01/А02 и неизменности старых материалов."""
import time
import unittest
import json

from sqlalchemy import event, select
from components.models import (Article, ResearchSuggestion, ResearchSource, ArticleCitation,
                               HistoricalAssertion, AssertionDecision, HistoricalAssertionGroup, AssertionEvidence, ArticleRevision, ArticleSource)
from services.historical_assertions import create_group, create_assertion, add_evidence, link_alternatives, review_assertion, list_groups, list_decisions, list_links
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

    def test_a025_r01_question_cannot_use_retargeted_exact_evidence(self):
        g,a,b,row=self.make_question()
        survivor=ArticleCitation(article_id=self.article.id,source_id=self.source.id,pages="32")
        self.db.add(survivor);self.db.flush()
        proof=add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,
                           article_citation_id=self.citation.id,character="supports",quote="Исходная цитата")
        row=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                       fragment=row.evidence_text,reason="Точная выписка")
        self.db.commit()
        self.citation.source_id=self.second_source.id
        self.db.commit()
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
                             reason="Устаревший вопрос",detail={"assertion_id":a.id,"evidence_ids":[proof.id]})
        row=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                       fragment=row.evidence_text,reason="Актуальный вопрос")
        before=(row.version,row.status,row.payload_json,json.dumps(row.decision_history),g.editor_version)
        # Даже после актуализации материала нельзя подставить ID повреждённой ссылки.
        for actor in (self.editor.id,self.admin.id):
            with self.assertRaises(PermissionError):
                resolve_question(self.db,actor,row.id,expected_version=row.version,action="accept",
                                 reason="Подмена",detail={"assertion_id":a.id,"evidence_ids":[proof.id]})
            self.assertEqual((row.version,row.status,row.payload_json,json.dumps(row.decision_history),g.editor_version),before)
            self.assertFalse(a.is_primary)
            self.assertEqual(self.db.query(AssertionDecision).count(),0)
        admin_payload=serialize_questions(self.db,self.admin.id,[row])[0]["payload"]
        historical=next(e for variant in admin_payload["alternatives"] for e in variant["evidence"] if e["id"]==proof.id)
        self.assertFalse(historical["admissible"])
        self.assertEqual(historical["quote"],"Исходная цитата")
        self.assertEqual(row.payload_json,before[2])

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
        service_rows=get_article_questions(self.db,self.editor.id,self.article.id)
        self.assertNotIn("СЕКРЕТ R01",service_rows[0].payload_json)
        self.assertEqual(row.payload_json,raw)
        entries=list_groups(self.db,self.editor.id,self.entity.id)[0].assertions
        self.assertNotIn("СЕКРЕТ R01",[entry.value_text for entry in entries])

    def test_r02_reconsideration_updates_technical_citation(self):
        self.article.content="<p>Старая спорная ссылка [12]</p>"
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="citation"))
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
            reason="Источник А",detail={"source_id":self.source.id,"pages":"7"})
        other_article=Article(title="Другой материал",slug="r02-other",status="published",content="<p>Ссылка</p>",author_id=self.other.id)
        self.db.add(other_article);self.db.flush()
        independent=ArticleCitation(article_id=other_article.id,source_id=self.source.id,pages="99")
        self.db.add(independent);self.db.flush()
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
        self.assertEqual(independent.source_id,self.source.id)
        self.assertEqual(independent.pages,"99")
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="reopen",reason="Проверка отката")
        from unittest.mock import patch
        from services.article_revisions import record_revision
        def fail_after(*args,**kwargs):
            if kwargs.get("reason")=="research_source_after":raise RuntimeError("Искусственная ошибка")
            return record_revision(*args,**kwargs)
        version=row.version
        with patch("services.article_revisions.record_revision",side_effect=fail_after), self.assertRaises(RuntimeError):
            resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="accept",reason="Откат",
                             detail={"source_id":self.source.id})
        self.db.expire_all()
        self.assertEqual(self.db.get(ArticleCitation,key).source_id,self.second_source.id)
        self.assertEqual(row.status,"pending")
        self.assertEqual(row.version,version)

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


    def test_r01_history_and_links_remain_but_hidden_payload_is_redacted(self):
        g,a,b,row=self.make_question()
        private=Article(title="Другой владелец",slug="r01-other",content="<p>Данные</p>",
                        status="published",author_id=self.other.id)
        self.db.add(private);self.db.flush()
        cite=ArticleCitation(article_id=private.id,source_id=self.source.id,pages="83")
        self.db.add(cite);self.db.flush()
        hidden=create_assertion(self.db,self.admin.id,g.id,value_kind="text",value_text="Закрытая версия",
                                origin_article_id=private.id,provenance="Секрет R01")
        evidence=add_evidence(self.db,self.admin.id,hidden.id,source_id=self.source.id,
                    article_citation_id=cite.id,character="supports",quote="Секретная цитата")
        link_alternatives(self.db,self.admin.id,a.id,hidden.id,"contradiction",note="Скрытая связь")
        row=register_assertion_question(self.db,self.admin.id,article_id=self.article.id,group_id=g.id,
                                      fragment=row.evidence_text,reason="Секретная причина")
        resolve_question(self.db,self.admin.id,row.id,expected_version=row.version,action="accept",
            reason="Секретное решение",detail={"assertion_id":hidden.id,"evidence_ids":[evidence.id]})
        before=json.dumps(row.decision_history,ensure_ascii=False)
        private.status="draft"; cite.source_id=self.second_source.id;self.db.flush()
        safe=json.dumps(serialize_questions(self.db,self.editor.id,[row]),ensure_ascii=False)
        for marker in ("Закрытая версия","Секрет R01","Секретная цитата","Секретное решение"):
            self.assertNotIn(marker,safe)
        self.assertIn("Секретное решение",before)
        self.assertEqual(json.dumps(row.decision_history,ensure_ascii=False),before)
        self.assertTrue(all(d.argument!="Секретное решение" for d in list_decisions(self.db,self.editor.id,hidden.id)))
        self.assertEqual(len(list_decisions(self.db,self.admin.id,hidden.id)),1)
        self.assertFalse(any(link.note=="Скрытая связь" for link in list_links(self.db,self.editor.id,g.id)))
        private.status="published";self.db.flush()
        safe=json.dumps(serialize_questions(self.db,self.editor.id,[row]),ensure_ascii=False)
        self.assertNotIn("Секретная цитата",safe)
        self.editor.user_data={"role":"viewer"};self.db.flush()
        with self.assertRaises(PermissionError):
            serialize_questions(self.db,self.editor.id,[row])
        self.editor.user_data={"role":"editor"};self.db.flush()
        self.article.author_id=self.other.id;self.db.flush()
        with self.assertRaises(PermissionError):
            serialize_questions(self.db,self.editor.id,[row])

    def test_r02_existing_independent_citation_and_idempotent_changes(self):
        self.article.content="<p>Исходный HTML [12]</p>"
        refresh_article_citation_suggestions(self.db,self.article)
        row=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="citation"))
        from services.research_sources import CANONICAL_SOURCE_FIELDS,canonical_source_data,source_fingerprint
        for position,cite in enumerate(self.article.citations):
            cite.position=position
            fields={name:getattr(cite.source,name) for name in CANONICAL_SOURCE_FIELDS}
            canonical=canonical_source_data(fields)
            cite.source.source_type=canonical["source_type"]
            cite.source.fingerprint=source_fingerprint(fields)
            self.article.sources.append(ArticleSource(**fields,position=position,pages=cite.pages,note=cite.note))
        self.db.flush()
        old=self.citation
        original_key,original_source=old.citation_key,old.source_id
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
            reason="Использовать существующую",detail={"source_id":self.source.id,"article_citation_id":old.id})
        self.assertEqual(row.decision_history[-1]["detail"]["citation_id"],old.id)
        def reopen_accept(source,**detail):
            resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="reopen",reason="Пересмотр")
            resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
                 reason="Новое решение",detail={"source_id":source,**detail})
            return self.db.get(ArticleCitation,row.decision_history[-1]["detail"]["citation_id"])
        technical=reopen_accept(self.second_source.id)
        self.assertNotEqual(technical.id,old.id)
        self.assertEqual((old.citation_key,old.source_id),(original_key,original_source))
        self.assertEqual(technical.pages,"31")
        key=technical.citation_key
        revisions=self.db.query(ArticleRevision).count()
        self.assertEqual(reopen_accept(self.second_source.id).citation_key,key)
        self.assertEqual(self.db.query(ArticleRevision).count(),revisions)
        previous=self.db.query(ArticleRevision).order_by(ArticleRevision.id.desc()).first()
        self.assertTrue(any(item.get("citation_key")==key and item.get("pages")=="31" for item in previous.snapshot["sources"]))
        self.assertEqual(reopen_accept(self.second_source.id,pages="42").pages,"42")
        self.assertEqual(technical.citation_key,key)
        mirror=next(source for source in self.article.sources if source.position==technical.position)
        self.assertEqual(mirror.pages,"42")
        self.assertEqual(mirror.title,self.second_source.title)
        original=self.article.content
        from services.article_revisions import restore_snapshot
        restore_snapshot(self.db,self.article,previous.snapshot)
        self.db.flush()
        self.assertEqual(next(c for c in self.article.citations if c.citation_key==key).pages,"31")
        self.assertEqual(self.article.content,original)
        self.assertEqual(self.db.query(ResearchSource).count(),2)
        refresh_article_citation_suggestions(self.db,self.article)
        self.assertEqual(self.db.query(ResearchSuggestion).count(),1)

    def test_r03_material_and_editor_versions_do_not_mix(self):
        g,a,b,row=self.make_question()
        resolve_question(self.db,self.editor.id,row.id,expected_version=row.version,action="accept",
                         reason="Принято",detail={"assertion_id":a.id})
        identity=row.id
        self.article.content += "<p>Несвязанный абзац</p>"
        review_assertion(self.db,self.admin.id,b.id,public=True,argument="Публичность")
        again=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                        fragment=row.evidence_text,reason="Повтор")
        self.assertEqual(again.id,identity)
        self.assertEqual(again.status,"accepted")
        link_alternatives(self.db,self.editor.id,a.id,b.id,"compatible",note="Новый характер")
        again=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                       fragment=row.evidence_text,reason="Новая связь")
        self.assertEqual(again.status,"pending")
        version=again.version
        self.source.title="Уточнённая библиография"; self.db.flush()
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,row.id,expected_version=version,action="reject",reason="Устарело")
        again=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                       fragment=row.evidence_text,reason="Новый источник")
        self.assertGreater(again.version,version)
        stable=again.version
        self.assertEqual(register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                       fragment=row.evidence_text,reason="Повтор").version,stable)

    def test_r04_distinct_contexts_survive_formatting_and_movement(self):
        fragment="Дата 1862 или 1863"
        self.article.content=f"<p>Первое место: {fragment}</p><p>Второе место: {fragment}</p>"
        g=create_group(self.db,self.editor.id,self.entity.id,"birth_date","locations")
        for year in (1862,1863):
            create_assertion(self.db,self.editor.id,g.id,value_kind="date",
                             date={"date_qualifier":"exact","start_year":year})
        def register(index):
            return register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                                               fragment=fragment,reason="Спор",occurrence=index)
        first,second=register(0),register(1)
        self.assertNotEqual(first.id,second.id)
        self.article.content=f"<p>Добавлен абзац</p><p>Второе место: <strong>{fragment}</strong></p><p>Первое место: {fragment}</p>"
        self.assertEqual(register(0).id,second.id)
        self.assertEqual(register(1).id,first.id)
        resolve_question(self.db,self.editor.id,first.id,expected_version=first.version,action="reject",reason="Решено")
        self.assertEqual(register(1).status,"rejected")
        self.article.content=f"<p>Второе место: {fragment}</p><p>Изменённый контекст: {fragment}</p>"
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,first.id,expected_version=first.version,action="reopen",reason="Контекст")
        self.article.content="<p>Фрагмент удалён</p>"
        with self.assertRaises(ReviewConflict):
            resolve_question(self.db,self.editor.id,second.id,expected_version=second.version,action="reject",reason="Нет текста")

    def test_r04_legacy_locator_initializes_without_new_question(self):
        from services.research_review import _basis,_digest
        g,a,b,row=self.make_question()
        old_id,old_fingerprint=row.id,row.fingerprint
        row.payload_json=json.dumps({"reason":"До миграции","alternatives":_basis(self.db,g.id)})
        row.basis_hash=_digest(_basis(self.db,g.id));row.status="accepted"
        again=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=g.id,
                fragment=row.evidence_text,reason="Обновление алгоритма")
        self.assertEqual((again.id,again.fingerprint,again.status),(old_id,old_fingerprint,"accepted"))
        self.assertIn("locator",json.loads(again.payload_json))


    def test_r01_a01_a02_complete_old_article_public_exports(self):
        from services.public_content import get_public_article
        from services.public_sources import get_public_source
        from services.scientific_export import prepare_article_export,article_bibliography_export
        from services.document_export import render_docx,render_pdf
        from components.models.cache_version import get_public_cache_version
        from zipfile import ZipFile
        from io import BytesIO
        fragment="Дата 1862 или 1863"
        html=f'<p><strong>{fragment}</strong> [12] <a href="https://example.test/scan">архив</a></p><table><tr><td>Историческая запись</td></tr></table><figure><img src="https://example.test/image.png"><figcaption>Подпись</figcaption></figure>'
        self.article.content=html
        source_a=ResearchSource(title="Источник Альфа",source_type="archive",fingerprint="c"*64)
        source_b=ResearchSource(title="Источник Бета",source_type="archive",fingerprint="d"*64)
        self.db.add_all([source_a,source_b]);self.db.flush()
        refresh_article_citation_suggestions(self.db,self.article)
        citation=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="citation"))
        group=create_group(self.db,self.editor.id,self.entity.id,"birth_date","integration")
        a=create_assertion(self.db,self.editor.id,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1862})
        b=create_assertion(self.db,self.editor.id,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1863})
        add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="supports")
        add_evidence(self.db,self.editor.id,b.id,source_id=self.second_source.id,character="supports")
        link_alternatives(self.db,self.editor.id,a.id,b.id,"contradiction",question_article_id=self.article.id,
                         fragment=fragment,note="Разные даты")
        assertion=self.db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.suggestion_type=="assertion"))
        self.db.commit()
        original=(self.article.title,self.article.slug,self.article.created_at,self.article.author_id,self.article.updated_at)
        self.assertEqual(question_stats(self.db,self.editor.id)["research_questions"],2)
        token_before=get_public_cache_version(self.db)
        resolve_question(self.db,self.admin.id,citation.id,expected_version=citation.version,action="accept",
            reason="Альфа",detail={"source_id":source_a.id,"pages":"7"})
        self.db.commit()
        self.assertNotEqual(get_public_cache_version(self.db),token_before)
        self.assertIsNotNone(get_public_source(self.db,source_a.id))
        self.assertEqual(question_stats(self.db,self.editor.id)["research_questions"],1)
        resolve_question(self.db,self.editor.id,assertion.id,expected_version=assertion.version,action="accept",
                         reason="Первый вариант",detail={"assertion_id":a.id})
        add_evidence(self.db,self.editor.id,b.id,source_id=self.source.id,character="refutes",quote="Новые данные")
        assertion=register_assertion_question(self.db,self.editor.id,article_id=self.article.id,group_id=group.id,
                                              fragment=fragment,reason="Новое основание")
        self.assertEqual(assertion.status,"pending")
        resolve_question(self.db,self.admin.id,citation.id,expected_version=citation.version,action="reopen",reason="Пересмотр")
        resolve_question(self.db,self.admin.id,citation.id,expected_version=citation.version,action="accept",
                         reason="Бета",detail={"source_id":source_b.id})
        self.db.commit()
        self.assertIsNone(get_public_source(self.db,source_a.id))
        self.assertIsNotNone(get_public_source(self.db,source_b.id))
        public=get_public_article(self.db,self.article.slug)
        self.assertEqual(public.content,html)
        export=prepare_article_export(public,"https://example.test/old")
        titles=[r.title for r in export.bibliography]
        self.assertIn("Источник Бета",titles)
        self.assertNotIn("Источник Альфа",titles)
        docx=render_docx(export)
        with ZipFile(BytesIO(docx)) as package:
            self.assertIn("Источник Бета",package.read("word/document.xml").decode())
        self.assertTrue(render_pdf(export).startswith(b"%PDF-"))
        for fmt in ("bibtex","ris"):
            result=article_bibliography_export(export,fmt,sources=True)
            if isinstance(result,bytes):result=result.decode()
            self.assertIn("Источник Бета",result)
            self.assertNotIn("Источник Альфа",result)
        refresh_article_citation_suggestions(self.db,self.article)
        self.assertEqual(self.db.query(ResearchSuggestion).count(),2)
        self.assertEqual(self.article.content,html)
        self.assertEqual((self.article.title,self.article.slug,self.article.created_at,self.article.author_id,self.article.updated_at),original)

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
