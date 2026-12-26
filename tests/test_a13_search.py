"""Public search only: fixtures never send anything externally."""
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import test_search_structured as fixtures
from components.models import Article, ArticleCitation, ResearchSource, EventCitation, HistoricalEntity, ArticleProfile
from services.public_search import ranked_public_identities, SearchLimit
from services.historical_assertions import create_group, create_assertion, add_evidence, review_assertion
from services.public_historical_assertions import compare_public_entity_assertions

class A13SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.StructuredSearchRuntimeTests.setUpClass()

    def setUp(self):
        self.case=fixtures.StructuredSearchRuntimeTests(methodName="test_kind_period_place_and_event_type_find_exact_fact")
        self.case.setUp()
        self.db=self.case.fixture.db
        self.article=self.case.fixture.article
        self.person=self.case.person
        self.article.profile.alternate_names="Іоаннъ Петровъ; Александръ Смирновъ"
        self.article.profile.church_rank="Диакон"
        self.case.fixture.draft.profile.alternate_names="Секретноеимя"
        self.case.fixture.author.role="admin"
        self.db.commit()

    def tearDown(self):
        self.case.tearDown()

    def search(self, **params):
        return self.case.fixture._get(self.case.fixture._url("public.search")+"?"+urlencode(params)).get_data(as_text=True)

    def test_alias_rank_and_typo_remain_candidates(self):
        for query in ("Иоанн Петров","Александр Смирнов","Иван Петраов","дьякон Иван"):
            with self.subTest(query=query):
                found=ranked_public_identities(self.db,query)
                self.assertEqual([x.entity_id for x in found],[self.person.id])
        self.assertIn("опечатка",ranked_public_identities(self.db,"Иван Петраов")[0].label)
        self.assertEqual(ranked_public_identities(self.db,"Секретноеимя"),[])
        self.assertEqual(ranked_public_identities(self.db,"протодиакон Иван"),[])
        self.assertIn("Сопоставить исторические версии",self.search(question="сравнить источники: Иоанн Петров"))
        self.db.get(Article,self.article.id).status="draft";self.db.commit()
        self.assertEqual(ranked_public_identities(self.db,"Иоанн Петров"),[])
        body=self.search(compare=self.person.id)
        self.assertIn("Объект недоступен для публичного сравнения",body)
        self.assertNotIn("Сопоставление исторических версий: Иван Петров",body)

    def test_comparison_preserves_versions_and_withdrawal(self):
        source=ResearchSource(title="Источник А",source_type="archive",fingerprint="a13-a")
        other=ResearchSource(title="Источник Б",source_type="archive",fingerprint="a13-b")
        first=ArticleCitation(source=source,article=self.article,pages="15")
        second=ArticleCitation(source=other,article=self.article,pages="26")
        self.db.add_all([first,second]);self.db.flush()
        actor=self.case.fixture.author.id
        group=create_group(self.db,actor,self.person.id,"birth_date","birth")
        for year,cit,status in ((1890,first,"confirmed"),(1891,second,"disputed")):
            assertion=create_assertion(self.db,actor,group.id,value_kind="date",
                date={"date_qualifier":"exact","start_year":year},origin_article_id=self.article.id)
            proof=add_evidence(self.db,actor,assertion.id,source_id=cit.source_id,
                article_citation_id=cit.id,character="supports")
            review_assertion(self.db,actor,assertion.id,status=status,public=True,
                argument="Синтетическая проверка",evidence_ids=[proof.id])
        self.case.public_event.citations.append(EventCitation(source=source,pages="42",quote="Прямое свидетельство"))
        self.db.commit()
        body=self.search(compare=self.person.id)
        for marker in ("1890","1891","Источник А","Источник Б","Спорная версия","Несколько версий","Прямое свидетельство"):
            self.assertIn(marker,body)
        self.db.delete(second);self.db.commit()
        body=self.search(compare=self.person.id)
        self.assertNotIn("Источник Б",body)
        self.assertNotIn("1891",body)
        self.assertEqual(len(compare_public_entity_assertions(self.db,self.person.id)[0].alternatives),1)

    def test_bounded_and_ambiguous_request(self):
        with patch("services.public_search.MAX_PROFILES",1):
            with self.assertRaises(SearchLimit):
                ranked_public_identities(self.db,"Иван")
            self.assertIn("Слишком много открытых паспортов",self.search(q="Иван"))
        with patch("services.public_search.MAX_VARIANTS",1):
            self.assertIn("Слишком много вариантов",self.search(q="Иван"))
        self.assertIn("Сократите запрос",self.search(q="а"*121))
        response=self.case.fixture._get(self.case.fixture._url("public.search")+"?q=Иван")
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertNotIn("mc.yandex.ru",response.get_data(as_text=True))
        body=self.search(question="кто служил и был назначен в Покровском храме в 1890-х")
        self.assertIn("Уточните неоднозначный вопрос",body)
        self.assertNotIn("Служение в Покровском храме",body)

    def test_identity_and_nonplace_questions_survive_place_limit(self):
        for i in range(501):
            article=Article(title=f"Место {i}",slug=f"a13-place-{i}",status="published",
                content="<p>Фикстура.</p>",author=self.case.fixture.author,category=self.case.fixture.category)
            entity=HistoricalEntity(kind="place",canonical_name=f"Место {i}",slug=f"a13-place-entity-{i}",primary_article=article)
            article.profile=ArticleProfile(kind="article",entity=entity)
            self.db.add(article)
        self.db.commit()
        for query in ("найти: Иван Петров", "сравнить источники: Иван Петров"):
            body=self.search(question=query)
            self.assertIn("Иван Петров",body)
            self.assertIn("Сопоставить исторические версии",body)
            self.assertNotIn("Не удалось уверенно разобрать вопрос",body)
            self.assertNotIn("Иван Петров Черновой",body)
        body=self.search(question="кто служил в 1890-х")
        self.assertIn("Служение в Покровском храме",body)
        for query in ("кто служил в Покровском храме в 1890-х", "кто служил Покровский храм в 1890-х", "кто служил в Roma в 1890-х"):
            body=self.search(question=query)
            self.assertIn("Уточните неоднозначный вопрос",body)
            self.assertNotIn("Служение в Покровском храме",body)
