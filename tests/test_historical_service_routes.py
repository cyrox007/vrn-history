"""A08.2 exact historical map originals and evidence-only ministry geography."""
import json
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict
from components.models import (ArchivePage,Article,ArticleCitation,HistoricalEntity,HistoricalEntityGeography,
    HistoricalAssertion,HistoricalGeographyObservation,User,ArticleProfile)
from services.archive_pages import replace_page_scan,change_page_visibility
from services.dictionary import citation_token
from services.geography_observations import save_observation,public_observations
from services.genealogy import public_person
from services.historical_assertions import create_group,review_assertion
from services.parish_history import add_parish_variant
from services.research_review import ReviewConflict
from services.service_routes import public_service_route
from test_parish_history import seed
from test_archive_pages import sample_scan
import test_admin_runtime_routes as fixtures


def save_position(db,ids,entity_id,**kw):
    c=db.get(ArticleCitation,ids["citation"]);data=dict(kind="position",label="Свидетельство координат",
        start_year="1800",end_year="1950",precision="approximate",latitude="51",longitude="39",
        citation_id=c.id,citation_token=citation_token(c,c.article,c.source),expected_version=0)
    data.update(kw)
    row,_=save_observation(db,ids["actor"],entity_id,MultiDict(data));db.commit();return row


def add_event(db,ids,title,kind="parish_service",year=1901,qualifier="exact",end=None,group=None,status="confirmed",person=None,**kw):
    actor=db.get(User,ids["actor"]);article=db.get(Article,ids["article"])
    group=group or create_group(db,actor.id,ids["church"],"parish_history",title)
    data=dict(event_type=kind,title=title,description="Синтетическое документальное свидетельство",article_citation_id=ids["citation"],
        person_id=person or ids["person"],role="priest",date=dict(date_qualifier=qualifier,start_year=year,end_year=end),**kw)
    a=add_parish_variant(db,actor,article,group,data)
    review_assertion(db,actor.id,a.id,status=status,public=True,primary=False,argument="Проверено",evidence_ids=[e.id for e in a.evidence])
    db.commit();return a,group


class HistoricalServiceRouteTests(TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp()
        self.db=self.fx.db;self.client=self.fx.client
        self.ids=seed(self.db,self.fx.admin,self.fx.article);self.db.commit()
        self.person=self.db.get(HistoricalEntity,self.ids["person"])
        self.map=self.fx._url("public.historical_map")
    def tearDown(self):self.fx.tearDown()

    def map_form(self,**kw):
        c=self.db.get(ArticleCitation,self.ids["citation"]);p=self.db.get(ArchivePage,self.ids["page"],populate_existing=True)
        data=dict(kind="historical_map",label="Историческая карта по документу",start_year=1901,end_year=1901,
            precision="unknown",citation_id=c.id,citation_token=citation_token(c,c.article,c.source),expected_version=0,
            map_page_id=p.id,map_page_revision=p.revision,map_page_sha256=p.sha256)
        data.update(kw);return MultiDict(data)

    def test_exact_map_scan_replacement_and_public_archive_compatibility(self):
        form=self.map_form()
        row,changed=save_observation(self.db,self.ids["actor"],self.ids["church"],form);self.db.commit()
        self.assertTrue(changed);rid=row.id
        _,changed=save_observation(self.db,self.ids["actor"],self.ids["church"],form);self.db.commit();self.assertFalse(changed)
        r=self.client.get(self.map,query_string={"year_from":1901})
        self.assertEqual(200,r.status_code)
        soup=BeautifulSoup(r.data,"html.parser")
        link=soup.find("a",string="Открыть точный оригинал карты (версия 1)")["href"]
        self.assertIn("revision=1",link);self.assertIn("sha=",link)
        detail=self.client.get(link);self.assertEqual(200,detail.status_code)
        image=BeautifulSoup(detail.data,"html.parser").select_one("figure img")["src"]
        old=self.client.get(image);self.assertEqual(200,old.status_code)
        original=self.db.get(ArchivePage,self.ids["page"]).scan_data
        self.assertEqual(original,old.data)
        change_page_visibility(self.db,self.ids["actor"],self.ids["source"],self.ids["page"],public=False,expected_revision=1);self.db.commit()
        self.assertEqual([],public_observations(self.db)[0]);self.assertEqual(404,self.client.get(image).status_code)
        replacement=sample_scan(size=(50,40))
        replace_page_scan(self.db,self.ids["actor"],self.ids["source"],self.ids["page"],expected_revision=1,reason="Другой оригинал",stream=BytesIO(replacement));self.db.commit()
        change_page_visibility(self.db,self.ids["actor"],self.ids["source"],self.ids["page"],public=True,expected_revision=2);self.db.commit()
        self.assertEqual([],public_observations(self.db)[0])
        self.assertEqual(404,self.client.get(link).status_code);self.assertEqual(404,self.client.get(image).status_code)
        generic=self.fx._url("public.archive_page_image",source_id=self.ids["source"],page_id=self.ids["page"])
        self.assertEqual(replacement,self.client.get(generic).data)
        with self.assertRaises(ReviewConflict):save_observation(self.db,self.ids["actor"],self.ids["church"],form,rid)
        self.db.rollback()
        row,_=save_observation(self.db,self.ids["actor"],self.ids["church"],self.map_form(expected_version=1),rid);self.db.commit()
        self.assertEqual(2,row.map_page_revision);self.assertEqual(1,len(public_observations(self.db)[0]))
        self.db.get(ArticleCitation,self.ids["citation"]).pages="42-43";self.db.commit()
        self.assertEqual([],public_observations(self.db)[0])
        with self.assertRaises(ReviewConflict):save_observation(self.db,self.ids["actor"],self.ids["church"],self.map_form())
        self.db.rollback()

    def test_route_period_no_fictitious_line_conflict_and_revocation(self):
        church,other=self.ids["church"],self.ids["other"]
        save_position(self.db,self.ids,church)
        other_geo=self.db.get(HistoricalEntity,other);other_geo.geography=HistoricalEntityGeography(latitude=52,longitude=40,precision="exact");self.db.commit()
        service,_=add_event(self.db,self.ids,"Подтверждённое служение",kind="parish_service_period",year=1900,qualifier="between",end=1903)
        transfer,_=add_event(self.db,self.ids,"Перевод по документу",kind="parish_transfer",year=1901,related_church_id=other,related_role="transfer_from")
        add_event(self.db,self.ids,"Назначение",kind="parish_appointment",year=1901)
        add_event(self.db,self.ids,"Неопределённое свидетельство",qualifier="circa",year=1901)
        _,g=add_event(self.db,self.ids,"Конфликтная запись",year=1901)
        add_event(self.db,self.ids,"Противоречащая запись",year=1920,group=g,status="tentative")
        # A competing event with a *different* public person must not disappear due to the person filter.
        alternative_article=Article(title="Другая персона",slug="alternative-route-person",status="published",content="<p>Другая персона</p>")
        alternative_person=HistoricalEntity(kind="person",canonical_name="Другая персона",slug="alternative-person",primary_article=alternative_article)
        alternative_article.profile=ArticleProfile(kind="person",entity=alternative_person)
        self.db.add(alternative_article);self.db.commit()
        _,different_group=add_event(self.db,self.ids,"Конфликт другого лица",year=1901)
        add_event(self.db,self.ids,"Другая версия лица",year=1930,group=different_group,status="tentative",person=alternative_person.id)
        p=public_person(self.db,self.person.slug)
        rows,overflow=public_service_route(self.db,p,1901,1901)
        self.assertFalse(overflow);self.assertEqual({"Подтверждённое служение","Перевод по документу","Назначение"},{r["title"] for r in rows})
        t=next(r for r in rows if r["id"]==transfer.id)
        self.assertEqual(["Из храма","В храм"],[s["role"] for s in t["stops"]])
        self.assertIsNone(t["stops"][0]["point"]);self.assertEqual(51,t["stops"][1]["point"]["latitude"])
        data=BeautifulSoup(self.client.get(self.map,query_string={"person":p.slug,"year_from":1901,"year_to":1901}).data,"html.parser")
        self.assertEqual([],json.loads(data.select_one("#historical-boundary-data").text))
        self.assertEqual(3,len(json.loads(data.select_one("#historical-map-data").text)))
        self.assertIn("не физический путь",data.text);self.assertNotIn("Конфликтная запись",data.text);self.assertNotIn("Конфликт другого лица",data.text)
        self.assertIn(self.map+"?person="+p.slug,self.client.get(self.fx._url("public.person_detail",entity_slug=p.slug)).get_data(as_text=True))
        save_position(self.db,self.ids,church,latitude="51.3",start_year="1901",end_year="1901")
        rows,_=public_service_route(self.db,p,1901,1901)
        self.assertTrue(all(not stop["point"] for entry in rows for stop in entry["stops"]))
        all_rows,_=public_service_route(self.db,p)
        uncertain=next(r for r in all_rows if r["title"]=="Неопределённое свидетельство")
        self.assertIsNone(uncertain["stops"][0]["point"])
        self.db.get(HistoricalAssertion,service.id).is_public=False;self.db.commit()
        rows,_=public_service_route(self.db,p,1901,1901)
        self.assertNotIn("Подтверждённое служение",{r["title"] for r in rows})
        self.db.get(Article,self.ids["article"]).status="draft";self.db.commit()
        self.assertEqual([],public_service_route(self.db,p)[0])

    def test_person_search_excludes_private(self):
        hidden=self.db.get(HistoricalEntity,self.ids["hidden"])
        self.assertEqual(404,self.client.get(self.map,query_string={"person":hidden.slug}).status_code)
        response=self.client.get(self.map,query_string={"person_q":hidden.canonical_name})
        self.assertEqual(200,response.status_code)
        self.assertNotIn(hidden.slug,response.get_data(as_text=True))
        response=self.client.get(self.map,query_string={"person_q":self.person.canonical_name,"year_from":1901})
        self.assertEqual(200,response.status_code)
        self.assertIn("person="+self.person.slug,response.get_data(as_text=True))
        self.assertEqual("noindex, follow",response.headers["X-Robots-Tag"])

    def test_limit_is_applied_after_date_filter_but_before_alternative_choice(self):
        add_event(self.db,self.ids,"Первое событие",year=1901)
        add_event(self.db,self.ids,"Второе событие",year=1902)
        p=public_person(self.db,self.person.slug)
        with patch("services.service_routes.MAX_ROUTE_EVENTS",1):
            self.assertEqual(([],True),public_service_route(self.db,p))
            rows,overflow=public_service_route(self.db,p,1901,1901)
            self.assertFalse(overflow)
            self.assertEqual(["Первое событие"],[r["title"] for r in rows])
