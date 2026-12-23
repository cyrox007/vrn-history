"""Публичные исторические сведения: доступы, научный статус и совместимость архива."""
import json
import time
import unittest
from dataclasses import asdict
from uuid import uuid4

from bs4 import BeautifulSoup
from sqlalchemy import event

from components.models import (Article, ArticleCitation, ArticleProfile, AssertionEvidence,
    EventCitation, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity, HistoricalEvent,
    HistoricalEventParticipant, HistoricalRelation, HistoricalRelationEvidence, ResearchSource)
from services.public_historical_assertions import get_public_article_assertions,get_public_entity_assertions
import test_public_routes_runtime as public_tests


class PublicHistoricalAssertionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_tests.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture=public_tests.PublicRouteRuntimeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db=self.fixture.db
        self.article=self.fixture.article
        self.entity=self._entity(self.article,"Основная персона")
        self.source=self._source("Открытая метрическая книга")
        self.citation=self._cite(self.fixture.orphan,self.source)
        self.group=self._group()
        self.db.commit()

    def _entity(self, article, name, profile=True):
        row=HistoricalEntity(kind="person",canonical_name=name,slug=uuid4().hex,
                             primary_article_id=article.id)
        self.db.add(row);self.db.flush()
        if profile:
            self.db.add(ArticleProfile(article=article,entity=row,kind="person"))
        self.db.flush()
        return row

    def _article(self,status="published"):
        row=Article(title="Историческая публикация "+uuid4().hex,slug=uuid4().hex,
                    content="<p>Исходный архивный текст.</p>",status=status)
        self.db.add(row);self.db.flush()
        return row

    def _source(self,title,url=None):
        row=ResearchSource(title=title,source_type="archive",archive_code="Ф. 1. Оп. 2",
                           fingerprint=uuid4().hex*2,url=url)
        self.db.add(row);self.db.flush()
        return row

    def _cite(self,article,source,pages="27"):
        row=ArticleCitation(article=article,source=source,pages=pages)
        self.db.add(row);self.db.flush()
        return row

    def _group(self,entity=None,kind="birth_date"):
        row=HistoricalAssertionGroup(entity_id=(entity or self.entity).id,
            assertion_type=kind,fact_key="ВНУТРЕННИЙ-КЛЮЧ-"+uuid4().hex)
        self.db.add(row);self.db.flush()
        return row

    def _assertion(self,text,*,group=None,kind="text",status="confirmed",public=True,primary=False,
                   origin="default",source="default",citation="default",character="supports",**parts):
        if origin=="default":origin=self.article
        row=HistoricalAssertion(group_id=(group or self.group).id,value_kind=kind,
            value_text=text,status=status,is_public=public,is_primary=primary,
            origin_article_id=origin.id if origin else None,provenance="СЛУЖЕБНОЕ-ПРОИСХОЖДЕНИЕ",**parts)
        self.db.add(row);self.db.flush()
        if source=="default":source=self.source
        if citation=="default":citation=self.citation
        if source is not None:
            e=AssertionEvidence(assertion_id=row.id,source_id=source.id,
                article_citation_id=citation.id if citation else None,character=character,
                locator="л. 27",quote="ЗАКРЫТАЯ-ЦИТАТА",note="СЛУЖЕБНАЯ-ПОМЕТА",provenance="СЛУЖЕБНЫЙ-АРХИВ")
            self.db.add(e);self.db.flush()
        return row

    def _paths(self):
        return (self.fixture._url("public.article_detail_with_category",category_slug=self.fixture.category.slug,
                                  article_slug=self.article.slug),
                self.fixture._url("public.person_detail",entity_slug=self.entity.slug))

    def _page(self,path):
        r=self.fixture._get(path)
        self.assertEqual(r.status_code,200,r.data[:500])
        return BeautifulSoup(r.get_data(as_text=True),"html.parser")

    def _section(self,path):
        return self._page(path).select_one("section[aria-labelledby=historical-assertions-heading]")

    def test_complete_status_permission_evidence_matrix(self):
        expected=set()
        all_values=set()
        for status in ("unreviewed","confirmed","tentative","disputed","refuted"):
            for public in (False,True):
                for character in ("supports","refutes","context"):
                    label=f"МАТРИЦА-{status}-{int(public)}-{character}"
                    all_values.add(label)
                    self._assertion(label,status=status,public=public,character=character)
                    if public and status!="unreviewed" and (status!="confirmed" or character=="supports") and (status!="refuted" or character=="refutes"):
                        expected.add(label)
        self.db.commit()
        for path in self._paths():
            section=self._section(path)
            text=section.get_text(" ",strip=True)
            self.assertEqual({value for value in all_values if value in text},expected)
            self.assertNotIn("СЛУЖЕБН",str(section))

    def test_removed_origin_and_linked_entity_do_not_leave_public_fallback(self):
        origin=self._article()
        linked=self._entity(self._article(),"Открытая связанная персона А025")
        self._assertion("УТРАЧЕННЫЙ-ИСТОК",origin=origin)
        self._assertion("ЗАКРЫТЫЙ-ЗАПАСНОЙ-ТЕКСТ",kind="entity",value_entity_id=linked.id)
        self._assertion("Неизменное открытое свидетельство",citation=None)
        self.db.commit()
        for path in self._paths():
            text=self._section(path).get_text(" ",strip=True)
            self.assertIn("УТРАЧЕННЫЙ-ИСТОК",text)
            self.assertIn("Открытая связанная персона А025",text)
        self.db.delete(origin);self.db.delete(linked);self.db.commit()
        for path in self._paths():
            text=self._section(path).get_text(" ",strip=True)
            self.assertNotIn("УТРАЧЕННЫЙ-ИСТОК",text)
            self.assertNotIn("Открытая связанная персона А025",text)
            self.assertNotIn("ЗАКРЫТЫЙ-ЗАПАСНОЙ-ТЕКСТ",text)
            self.assertIn("Неизменное открытое свидетельство",text)

    def test_explicit_permission_is_not_primary_or_scientific_status(self):
        self._assertion(None,kind="date",date_qualifier="circa",start_year=1862,
                        calendar_style="julian",date_original="1862 приблизительно",status="tentative",primary=True)
        self._assertion(None,kind="date",date_qualifier="exact",start_year=1863,start_month=3,start_day=15)
        self._assertion("Версия 1864",status="disputed")
        self._assertion("Версия 1865",status="refuted",character="refutes")
        self._assertion("НЕПУБЛИЧНО-ОСНОВНОЕ",group=self._group(),public=False,primary=True)
        self._assertion("НЕОЦЕНЁННОЕ",status="unreviewed")
        self._assertion("БЕЗ-СВИДЕТЕЛЬСТВА",source=None)
        self._assertion("ПОДТВЕРЖДЕНО-ТАЙНО",character="context")
        self._assertion("НЕ-ОПРОВЕРГНУТО",status="refuted")
        self.db.commit()
        before=(self.article.content,self.article.updated_at,self.article.slug,self.article.author_id)
        for path in self._paths():
            section=self._section(path)
            self.assertIsNotNone(section)
            text=section.get_text(" ",strip=True)
            for visible in ("Около 1862 года","юлианский календарь","Предположительно",
                            "Основной вариант","15 марта 1863 года","Подтверждено",
                            "Версия 1864","Спорная версия","Версия 1865","Опровергнуто",
                            "Открытая метрическая книга","л. 27"):
                self.assertIn(visible,text)
            for secret in ("НЕПУБЛИЧНО-ОСНОВНОЕ","НЕОЦЕНЁННОЕ","БЕЗ-СВИДЕТЕЛЬСТВА","ПОДТВЕРЖДЕНО-ТАЙНО",
                           "НЕ-ОПРОВЕРГНУТО","ВНУТРЕННИЙ-КЛЮЧ","СЛУЖЕБНОЕ","ЗАКРЫТАЯ-ЦИТАТА",
                           "СЛУЖЕБНАЯ-ПОМЕТА","СЛУЖЕБНЫЙ-АРХИВ"):
                self.assertNotIn(secret,str(section))
            source_path=self.fixture._url("public.source_detail",source_id=self.source.id)
            self.assertTrue(section.select_one(f"a[href='{source_path}']"))
        actual=self.db.get(Article,self.article.id)
        self.assertEqual(before,(actual.content,actual.updated_at,actual.slug,actual.author_id))

    def test_sources_and_origins_fail_closed_and_revocation_is_immediate(self):
        hidden=self._source("ТАЙНЫЙ-ИСТОЧНИК","https://example.test/hidden")
        hidden_cite=self._cite(self.fixture.draft,hidden)
        same_source_closed_cite=self._cite(self.fixture.draft,self.source)
        malformed=self._source("<script>not executable</script>","javascript:alert(1)")
        malformed_cite=self._cite(self.fixture.orphan,malformed)
        just_public=self._assertion("ЯВНО-ОТКРЫТОЕ")
        self._assertion("СКРЫТОЕ-ТОЧНАЯ-ЦИТАТА",citation=same_source_closed_cite)
        self._assertion("СКРЫТОЕ-ИСТОЧНИК",source=hidden,citation=hidden_cite)
        self._assertion("СКРЫТОЕ-ПРЯМОЙ",source=hidden,citation=None)
        self._assertion("СКРЫТОЕ-НЕСОВПАДЕНИЕ",source=hidden,citation=self.citation)
        self._assertion("СКРЫТОЕ-ЧЕРНОВИК",origin=self.fixture.draft)
        self._assertion("СКРЫТОЕ-БЕЗ-ИСТОКА",origin=None)
        self._assertion("ПРЯМОЕ-ОТКРЫТОЕ",citation=None)
        self._assertion("<img onerror=alert(1)>Текст",source=malformed,citation=malformed_cite)
        self.db.commit()
        article_path,entity_path=self._paths()
        for path in (article_path,entity_path):
            section=self._section(path)
            self.assertIn("ЯВНО-ОТКРЫТОЕ",section.get_text())
            self.assertIn("ПРЯМОЕ-ОТКРЫТОЕ",section.get_text())
            self.assertNotIn("СКРЫТОЕ-",str(section))
            self.assertNotIn("ТАЙНЫЙ-ИСТОЧНИК",str(section))
            self.assertIsNone(section.select_one("script,img,[href^='javascript:']"))
        # Разрешение изменяется отдельно от статьи, её ранее прогретый кеш не участвует.
        # HTTP-декоратор закрывает сессию; меняем заново загруженную ORM-строку.
        assertion_id=just_public.id
        self.db.get(HistoricalAssertion,assertion_id).is_public=False
        self.db.commit()
        self.assertFalse(self.db.get(HistoricalAssertion,assertion_id).is_public)
        self.assertNotIn("ЯВНО-ОТКРЫТОЕ",self._section(article_path).get_text())
        orphan_id=self.fixture.orphan.id
        self.db.get(Article,orphan_id).status="draft"
        self.db.commit()
        self.assertEqual(self.db.get(Article,orphan_id).status,"draft")
        self.assertIsNone(self._section(article_path))
        self.assertIsNone(self._section(entity_path))

    def test_schema_citations_use_live_public_projection_without_asserting_versions(self):
        secret = self._source("НЕПУБЛИЧНАЯ-БИБЛИОГРАФИЯ")
        secret_citation = self._cite(self.fixture.draft, secret)
        self._assertion("СПОРНОЕ-ЗНАЧЕНИЕ", status="disputed", character="context")
        self._assertion("ТАЙНОЕ-ЗНАЧЕНИЕ", source=secret, citation=secret_citation)
        self.db.commit()
        for path in self._paths():
            schemas = [json.loads(node.string) for node in self._page(path).select('script[type="application/ld+json"]')]
            markup = json.dumps(schemas, ensure_ascii=False)
            self.assertIn(self.fixture.base_url + self.fixture._url("public.source_detail", source_id=self.source.id), markup)
            self.assertNotIn("НЕПУБЛИЧНАЯ-БИБЛИОГРАФИЯ", markup)
            self.assertNotIn("СПОРНОЕ-ЗНАЧЕНИЕ", markup)
            self.assertNotIn("ТАЙНОЕ-ЗНАЧЕНИЕ", markup)
            self.assertNotIn("СЛУЖЕБН", markup)
        self.db.get(Article,self.fixture.orphan.id).status="draft"
        self.db.commit()
        for path in self._paths():
            markup = " ".join(str(node.string) for node in self._page(path).select('script[type="application/ld+json"]'))
            self.assertNotIn(self.fixture._url("public.source_detail", source_id=self.source.id),markup)

    def test_legacy_unknown_scope_is_not_public(self):
        unknown=self._assertion("НЕУСТАНОВЛЕННАЯ-СВЯЗЬ",citation=None)
        self.db.query(AssertionEvidence).filter_by(assertion_id=unknown.id).one().citation_scope="unknown"
        self._assertion("ЯВНОЕ-ПРЯМОЕ-СВИДЕТЕЛЬСТВО",citation=None)
        self.db.commit()
        for path in self._paths():
            section=self._section(path)
            self.assertIsNotNone(section)
            self.assertNotIn("НЕУСТАНОВЛЕННАЯ-СВЯЗЬ",section.get_text())
            self.assertIn("ЯВНОЕ-ПРЯМОЕ-СВИДЕТЕЛЬСТВО",section.get_text())

    def test_event_citation_requires_current_public_event_and_matching_source(self):
        pub=HistoricalEvent(event_type="service",title="Открытое событие",origin_article_id=self.article.id)
        draft=HistoricalEvent(event_type="service",title="Закрытое событие",origin_article_id=self.fixture.draft.id)
        self.db.add_all([pub,draft]);self.db.flush()
        self.db.add_all([HistoricalEventParticipant(entity_id=self.entity.id,event_id=pub.id),
                         HistoricalEventParticipant(entity_id=self.entity.id,event_id=draft.id)])
        event_source=self._source("Открытый источник события")
        a=EventCitation(event_id=pub.id,source_id=event_source.id,pages="32")
        b=EventCitation(event_id=draft.id,source_id=event_source.id,pages="33")
        self.db.add_all([a,b]);self.db.flush()
        permitted=self._assertion("ОТКРЫТАЯ-ЦИТАТА-СОБЫТИЯ",source=None)
        hidden=self._assertion("ЗАКРЫТАЯ-ЦИТАТА-СОБЫТИЯ",source=None)
        self.db.add_all([AssertionEvidence(assertion_id=permitted.id,source_id=event_source.id,event_citation_id=a.id,character="supports"),
                         AssertionEvidence(assertion_id=hidden.id,source_id=event_source.id,event_citation_id=b.id,character="supports")])
        self.db.commit()
        article_path,_=self._paths()
        section=self._section(article_path)
        self.assertIn("ОТКРЫТАЯ-ЦИТАТА-СОБЫТИЯ",section.get_text())
        self.assertNotIn("ЗАКРЫТАЯ-ЦИТАТА-СОБЫТИЯ",section.get_text())
        pub_id=pub.id
        self.db.get(HistoricalEvent,pub_id).origin_article_id=self.fixture.draft.id
        self.db.commit()
        self.assertEqual(self.db.get(HistoricalEvent,pub_id).origin_article_id,self.fixture.draft.id)
        self.assertIsNone(self._section(article_path))

    def test_related_objects_use_current_public_visibility(self):
        linked=self._entity(self._article(),"Открытая сущность")
        hidden=self._entity(self._article("draft"),"ТАЙНАЯ-СУЩНОСТЬ")
        event=HistoricalEvent(event_type="service",title="Открытое событие",origin_article_id=self.article.id)
        private_event=HistoricalEvent(event_type="service",title="ТАЙНОЕ-СОБЫТИЕ",origin_article_id=self.fixture.draft.id)
        self.db.add_all([event,private_event]);self.db.flush()
        self.db.add_all([HistoricalEventParticipant(entity_id=self.entity.id,event_id=event.id),
                         HistoricalEventParticipant(entity_id=hidden.id,event_id=private_event.id)])
        rel=HistoricalRelation(source_entity_id=self.entity.id,target_entity_id=linked.id,relation_type="associated_with")
        private_rel=HistoricalRelation(source_entity_id=self.entity.id,target_entity_id=hidden.id,relation_type="associated_with")
        self.db.add_all([rel,private_rel]);self.db.flush()
        self.db.add_all([HistoricalRelationEvidence(relation_id=rel.id,origin_article_id=self.article.id),
                         HistoricalRelationEvidence(relation_id=private_rel.id,origin_article_id=self.article.id)])
        self._assertion("Не выводить внутренний текст",kind="entity",value_entity_id=linked.id)
        self._assertion("ТАЙНОЕ-ОПИСАНИЕ",kind="entity",value_entity_id=hidden.id)
        self._assertion("Не выводить внутренний текст",kind="event",event_id=event.id)
        self._assertion("ТАЙНОЕ-ОПИСАНИЕ",kind="event",event_id=private_event.id)
        self._assertion("Не выводить внутренний текст",kind="relation",relation_id=rel.id)
        self._assertion("ТАЙНОЕ-ОПИСАНИЕ",kind="relation",relation_id=private_rel.id)
        self._assertion("ТАЙНОЕ-УДАЛЁННОЕ",kind="entity")
        self.db.commit()
        for path in self._paths():
            section=self._section(path)
            text=section.get_text(" ",strip=True)
            self.assertIn("Открытая сущность",text)
            self.assertIn("Открытое событие",text)
            self.assertIn("Основная персона — связан с — Открытая сущность",text)
            self.assertNotIn("ТАЙН",str(section))
            self.assertNotIn("Не выводить внутренний текст",str(section))
            self.assertTrue(section.select_one("a[href='%s']"%self.fixture._url("public.person_detail",entity_slug=linked.slug)))

    def test_old_article_without_profile_and_no_n_plus_one(self):
        old=self._article()
        entity=self._entity(old,"Архивная сущность",profile=False)
        group=self._group(entity,"other")
        self._assertion("Сведения архивной публикации",group=group,origin=old)
        self.db.add_all([Article(title=f"Архив {i:04}",slug=f"archive-{i:04}",
            content="<p>Старый текст.</p>",status="published") for i in range(1500)])
        self.db.commit()
        path=self.fixture._url("public.article_detail",article_slug=old.slug)
        self.assertIn("Сведения архивной публикации",self._section(path).get_text())
        self.assertEqual(self.fixture._get(self.fixture._url("public.person_detail",entity_slug=entity.slug)).status_code,404)
        def measure():
            statements=[]
            def trace(*args):statements.append(args[2])
            self.db.expire_all()
            event.listen(self.fixture.engine,"before_cursor_execute",trace)
            try:
                begin=time.perf_counter()
                groups=get_public_article_assertions(self.db,old.id)
                ms=(time.perf_counter()-begin)*1000
                size=len(json.dumps([asdict(g) for g in groups],ensure_ascii=False).encode())
                return len(statements),ms,size
            finally:event.remove(self.fixture.engine,"before_cursor_execute",trace)
        small=measure()
        for i in range(59):self._assertion(f"Исторический вариант {i}",group=group,origin=old)
        self.db.commit()
        large=measure()
        print(f"A023_PUBLIC_PROFILE archive=1500 variants=1 SQL={small[0]} ms={small[1]:.2f} bytes={small[2]}; variants=60 SQL={large[0]} ms={large[1]:.2f} bytes={large[2]}")
        self.assertEqual(small[0],large[0])
        self.assertEqual(len(get_public_article_assertions(self.db,old.id)[0].alternatives),60)
        self.assertEqual(get_public_entity_assertions(self.db,entity.id),())
