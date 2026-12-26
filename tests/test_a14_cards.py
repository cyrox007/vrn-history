"""Public A14 card: compare visible records without inferring continuous history."""
import unittest
from datetime import datetime
from bs4 import BeautifulSoup
from sqlalchemy import event as sql_event
from components.models import (Article, ArticleProfile, HistoricalEvent, HistoricalEventParticipant,
    EventCitation, ArticleCitation, ArticleSource, ResearchSource, HistoricalEntity)
from services.historical_entities import get_public_entity, public_entity_timeline, TimelineLimit
from services.entity_card import public_card_bibliography
import test_historical_entity_routes as fixtures
import test_historical_service_routes as maps

def add_event(db,entity_id,article_id,title,qualifier,start=None,end=None,source_id=None,place_id=None):
    item=HistoricalEvent(event_type="service",title=title,date_qualifier=qualifier,
        start_year=start,end_year=end,origin_article_id=article_id,place_entity_id=place_id)
    if entity_id is not None:
        item.participants=[HistoricalEventParticipant(entity_id=entity_id)]
    if source_id is not None:
        item.citations=[EventCitation(source_id=source_id,pages="7",quote="Прямая цитата "+title)]
    db.add(item);db.flush();return item.id

class A14CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.HistoricalEntityRouteTests.setUpClass()

    def setUp(self):
        self.case=fixtures.HistoricalEntityRouteTests(methodName="test_person_card_and_article_link_render_end_to_end")
        self.case.setUp()
        self.db=self.case.fixture.db
        self.entity=self.case.entity.id
        self.article=self.case.fixture.article.id
        self.slug=self.case.entity.slug
        source=ResearchSource(title="Источник A14",source_type="archive",fingerprint="a14-source")
        citation=ArticleCitation(source=source,article_id=self.article,pages="7")
        self.db.add(citation);self.db.flush();self.source=source.id
        add_event(self.db,self.entity,self.article,"РАННЕЕ СВИДЕТЕЛЬСТВО","exact",1890,source_id=self.source)
        add_event(self.db,self.entity,self.article,"ПОЗДНЕЕ СВИДЕТЕЛЬСТВО","exact",1920)
        add_event(self.db,self.entity,self.article,"ОТКРЫТАЯ ГРАНИЦА","before",1930)
        add_event(self.db,self.entity,self.article,"НЕИЗВЕСТНАЯ ДАТА","unknown")
        add_event(self.db,self.entity,self.case.fixture.draft.id,"СКРЫТОЕ СОБЫТИЕ","exact",1890)
        self.db.commit()

    def tearDown(self):
        self.case.tearDown()

    def get(self,**params):
        from urllib.parse import urlencode
        return self.case.fixture._get(self.case.fixture._url("public.person_detail",entity_slug=self.slug)+"?"+urlencode(params))

    def test_compare_filters_preserve_uncertainty_and_no_store(self):
        response=self.get(year_from=1889,year_to=1891,compare_from=1919,compare_to=1921,event_type="service")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertEqual(response.headers["X-Robots-Tag"],"noindex, follow")
        soup=BeautifulSoup(response.data,"html.parser")
        selections=soup.select(".entity-selection")
        self.assertEqual(len(selections),2)
        first,second=[x.get_text(" ",strip=True) for x in selections]
        self.assertIn("РАННЕЕ СВИДЕТЕЛЬСТВО",first);self.assertNotIn("ПОЗДНЕЕ СВИДЕТЕЛЬСТВО",first)
        self.assertIn("ПОЗДНЕЕ СВИДЕТЕЛЬСТВО",second);self.assertNotIn("РАННЕЕ СВИДЕТЕЛЬСТВО",second)
        self.assertIn("Неопределённая датировка",first);self.assertIn("ОТКРЫТАЯ ГРАНИЦА",second)
        self.assertNotIn("НЕИЗВЕСТНАЯ ДАТА",first+second);self.assertNotIn("СКРЫТОЕ СОБЫТИЕ",first+second)
        self.assertIn("Прямой источник события не прикреплён",second)
        self.assertIn("Одна и та же запись в обеих выборках: 1",soup.get_text(" ",strip=True))
        for link in soup.select(".entity-card__nav a"):
            self.assertIsNotNone(soup.find(id=link["href"][1:]))
        self.assertEqual(self.get(year_from=1900,year_to=1899).status_code,400)
        self.assertEqual(self.get(compare_from=1900).status_code,400)
        self.assertEqual(self.get(event_type="fake").status_code,400)

    def test_caps_apply_after_visibility_and_no_duplicate_place_event(self):
        for i in range(110):
            add_event(self.db,self.entity,self.case.fixture.draft.id,f"СКРЫТО {i}","exact",1890)
        self.db.commit()
        statements=[]
        def observe(*args):statements.append(args[2])
        sql_event.listen(self.case.fixture.engine,"before_cursor_execute",observe)
        try:
            rows=public_entity_timeline(self.db,self.entity,start=1889,end=1891,max_events=2)
        finally:sql_event.remove(self.case.fixture.engine,"before_cursor_execute",observe)
        self.assertEqual(len(rows),2);self.assertLessEqual(len(statements),3)
        self.assertFalse(any(s.lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for s in statements))
        with self.assertRaises(TimelineLimit):
            public_entity_timeline(self.db,self.entity,start=1889,end=1891,max_events=1)
        with self.assertRaises(TimelineLimit):
            public_entity_timeline(self.db,self.entity,max_citations=0)
        self.db.get(Article,self.article).status="draft";self.db.commit()
        self.assertEqual(public_entity_timeline(self.db,self.entity),())
        self.assertEqual(self.get().status_code,404)

    def test_profile_cap_preserves_primary_and_bibliography(self):
        primary=self.db.get(Article,self.article)
        primary.created_at=datetime(2026,1,1)
        for i in range(4):
            article=Article(title=f"Другой материал {i}",slug=f"other-a14-{i}",status="published",
                content="<p>Фикстура.</p>",created_at=datetime(1900,1,1))
            article.profile=ArticleProfile(kind="person",entity_id=self.entity)
            self.db.add(article)
        self.db.commit()
        bundle=get_public_entity(self.db,"person",self.slug,include_events=False,max_profiles=2)
        self.assertEqual(bundle.primary_profile.article_id,self.article)
        self.assertEqual(len(bundle.profiles),2);self.assertTrue(bundle.profiles_truncated)
        self.assertEqual(bundle.events,())
        citations,legacy,overflow=public_card_bibliography(self.db,bundle.articles)
        self.assertFalse(overflow);self.assertEqual(len(citations),1);self.assertEqual(citations[0].source_id,self.source)
        self.assertFalse(legacy)

    def test_bibliography_deduplicates_before_public_cap(self):
        article=self.db.get(Article,self.article)
        for i in range(100):
            fields=dict(title=f"Фикстура {i:03d}",archive_code=f"Ф. {i+1}, оп. 1, д. 1")
            source=ResearchSource(source_type="archive",fingerprint=f"a14-duplicate-{i}",**fields)
            self.db.add_all([ArticleCitation(source=source,article=article,pages="7"),
                ArticleSource(article=article,pages="8",**fields)])
        self.db.add(ArticleSource(article=article,title="Самостоятельный прежний источник",archive_code="Ф. 999",pages="9"))
        self.db.add(ArticleSource(article_id=self.case.fixture.draft.id,title="СКРЫТАЯ БИБЛИОГРАФИЯ",archive_code="Ф. 1000"))
        self.db.commit()
        canonical,legacy,overflow=public_card_bibliography(self.db,[article,self.case.fixture.draft])
        self.assertFalse(overflow)
        self.assertEqual(len(canonical),101)
        self.assertEqual(len(legacy),1)
        merged=next(x for x in canonical if "Фикстура 099" in x.reference)
        self.assertEqual(len([x for x in canonical if "Фикстура 099" in x.reference]),1)
        self.assertEqual(len(merged.locators),2)
        body=self.get().get_data(as_text=True)
        self.assertIn("Фикстура 099",body)
        self.assertIn("Самостоятельный прежний источник",body)
        self.assertNotIn("СКРЫТАЯ БИБЛИОГРАФИЯ",body)
        self.assertNotIn("Библиография превышает предел",body)
        for i in range(99):
            self.db.add(ArticleSource(article=article,title=f"Независимый {i}",archive_code=f"Ф. {2000+i}"))
        self.db.commit()
        self.assertEqual(public_card_bibliography(self.db,[article]),((),(),True))

    def test_bibliography_does_not_merge_competing_source_identities(self):
        article=self.db.get(Article,self.article)
        fields=dict(title="Конкурентные экземпляры",archive_code="Ф. 888, оп. 1, д. 2")
        for i in range(2):
            canonical=ResearchSource(source_type="archive",fingerprint=f"a14-competing-{i}",**fields)
            self.db.add(ArticleCitation(source=canonical,article=article,pages=str(i+1)))
        self.db.add(ArticleSource(article=article,pages="3",**fields))
        self.db.commit()
        structured,legacy,overflow=public_card_bibliography(self.db,[article])
        self.assertFalse(overflow)
        self.assertEqual(len([x for x in structured if "Конкурентные" in x.reference]),2)
        self.assertEqual(len([x for x in legacy if "Конкурентные" in x.reference]),1)

class A14FocusedMapTests(unittest.TestCase):
    def setUp(self):
        self.case=maps.HistoricalServiceRouteTests()
        self.case.setUp()
    def tearDown(self):self.case.tearDown()

    def test_focus_only_live_geography_and_public_place_event(self):
        c=self.case
        maps.save_position(c.db,c.ids,c.ids["church"],label="ФОКУС А14")
        maps.save_position(c.db,c.ids,c.ids["other"],label="ДРУГОЙ ОБЪЕКТ",latitude="53")
        church=c.db.get(HistoricalEntity,c.ids["church"])
        slug=church.slug
        # A location card includes an event linked as place even without a participant.
        add_event(c.db,None,c.ids["article"],"СОБЫТИЕ В МЕСТЕ","exact",1900,place_id=church.id)
        add_event(c.db,church.id,c.ids["article"],"СОБЫТИЕ С ДВОЙНОЙ СВЯЗЬЮ","exact",1900,place_id=church.id)
        c.db.commit()
        card=c.client.get(c.fx._url("public.church_detail",entity_slug=slug))
        self.assertEqual(card.status_code,200)
        body=card.get_data(as_text=True)
        self.assertIn("СОБЫТИЕ В МЕСТЕ",body);self.assertIn("ФОКУС А14",body)
        self.assertEqual(body.count("СОБЫТИЕ С ДВОЙНОЙ СВЯЗЬЮ"),1)
        self.assertNotIn("ДРУГОЙ ОБЪЕКТ",body)
        focus=c.client.get(c.map,query_string={"entity":slug})
        self.assertEqual(focus.status_code,200)
        self.assertIn("ФОКУС А14",focus.get_data(as_text=True))
        self.assertNotIn("ДРУГОЙ ОБЪЕКТ",focus.get_data(as_text=True))
        self.assertEqual(focus.headers["X-Robots-Tag"],"noindex, follow")
        # Same source's exact locator changes: both geographic witnesses are withdrawn.
        c.db.get(ArticleCitation,c.ids["citation"]).pages="99";c.db.commit()
        self.assertNotIn("ФОКУС А14", c.client.get(c.map,query_string={"entity":slug}).get_data(as_text=True))
        self.assertNotIn("ФОКУС А14", c.client.get(c.fx._url("public.church_detail",entity_slug=slug)).get_data(as_text=True))
