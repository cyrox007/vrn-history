"""A08.1 synthetic sources, temporal filters, ACL and compatibility."""
import json
import unittest
from uuid import uuid4
from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict
from components.models import (Article,ArticleCitation,ResearchSource,HistoricalEntity,HistoricalEntityGeography,
    HistoricalGeographyObservation,UserActivity)
from components.models.research import ArticleProfile
from services.dictionary import citation_token
from services.geography_observations import save_observation,withdraw_observation,public_observations,parse_observation
from services.research_review import ReviewConflict
import test_admin_runtime_routes as fixtures

class GeographyObservationTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp()
        self.db=self.fx.db;self.client=self.fx.client
        self.original=self.fx.article.content
        e=HistoricalEntity(kind="place",canonical_name="Синтетическое поселение",slug="synthetic-settlement",primary_article=self.fx.article)
        self.fx.article.status="published";self.fx.article.profile=ArticleProfile(kind="article",entity=e)
        e.geography=HistoricalEntityGeography(latitude=52,longitude=40,label="Наследованная точка",precision="approximate")
        s=ResearchSource(title="Синтетический географический источник",source_type="archive",fingerprint=uuid4().hex)
        a=Article(title="Синтетическая карта-источник",slug="geography-source",content="<p>Карта</p>",status="published",author_id=self.fx.admin_id)
        c=ArticleCitation(source=s,article=a,pages="21")
        self.db.add_all([e,c]);self.db.commit();self.eid=e.id;self.cid=c.id;self.aid=a.id
        self.map=self.fx._url("public.historical_map")
        self.url=self.fx._url("admin.geography_observation",entity_id=self.eid)
    def tearDown(self):self.fx.tearDown()
    def form(self,**kwargs):
        c=self.db.get(ArticleCitation,self.cid,populate_existing=True)
        return MultiDict(dict(action="confirm",kind="position",label="Датированная точка",start_year="1850",end_year="1860",
            precision="approximate",latitude="51",longitude="39",citation_id=self.cid,expected_version=0,
            citation_token=citation_token(c,c.article,c.source),**{})|kwargs)
    def save(self,**kwargs):
        r,changed=save_observation(self.db,self.fx.admin_id,self.eid,self.form(**kwargs));self.db.commit();return r,changed
    def map_soup(self,**kwargs):
        r=self.client.get(self.map,query_string=kwargs);self.assertEqual(r.status_code,200);return BeautifulSoup(r.data,"html.parser")
    def test_exact_period_and_legacy_no_invention(self):
        self.save()
        self.save(kind="name",label="Прежнее название",latitude="",longitude="",start_year="1854",end_year="1854")
        self.save(kind="affiliation",label="Старая губерния",latitude="",longitude="",start_year="1850",end_year="1860")
        self.save(kind="disappearance",label="Исчезновение засвидетельствовано",latitude="",longitude="",start_year="1870",end_year="1870")
        self.save(kind="name",label="Название без установленной даты",latitude="",longitude="",start_year="",end_year="")
        self.save(kind="position",label="Альтернативное положение",latitude="51.1",longitude="39.1")
        self.assertEqual(4,len(public_observations(self.db,1854,1854)[0]))
        soup=self.map_soup(year_from=1854,year_to=1854)
        points=json.loads(soup.select_one("#historical-map-data").text)
        self.assertEqual(2,len(points));self.assertNotIn("Наследованная точка",soup.text)
        self.assertEqual(4,len(soup.select("#historical-observations li[data-observation-kind]")))
        self.assertNotIn("Исчезновение засвидетельствовано",soup.text)
        self.assertNotIn("Название без установленной даты",soup.text)
        all_soup=self.map_soup()
        self.assertIn("Наследованная точка",all_soup.text);self.assertIn("Название без установленной даты",all_soup.text)
        self.assertEqual(self.original,self.db.get(Article,self.fx.article_id).content)
        self.assertEqual(400,self.client.get(self.map,query_string={"year_from":1860,"year_to":1850}).status_code)
    def test_boundary_vertices_only_and_validation(self):
        row,_=self.save(kind="diocese_boundary",label="Засвидетельствованный отрезок",latitude="",longitude="",
            vertices="[[0,0],[1,1],[1,2]]",precision="exact")
        soup=self.map_soup(year_from=1855)
        boundary=json.loads(soup.select_one("#historical-boundary-data").text)
        self.assertEqual([[0,0],[1,1],[1,2]],boundary[0]["vertices"])
        self.assertNotEqual(boundary[0]["vertices"][0],boundary[0]["vertices"][-1])
        for bad in ("[[1,2],[1,2]]","[[0,0],[91,0]]","[[0,0],[NaN,0]]","[[0,179],[0,-179]]","[[0,0]]"):
            with self.assertRaises(ValueError):parse_observation(self.form(kind="deanery_boundary",latitude="",longitude="",vertices=bad))
        for kw in (dict(start_year="1850",end_year=""),dict(start_year="1860",end_year="1850"),dict(latitude="",longitude=""),dict(precision="unknown")):
            with self.assertRaises(ValueError):parse_observation(self.form(**kw))
        self.assertEqual(1,self.db.query(HistoricalGeographyObservation).count())
    def test_source_withdrawal_stale_and_atomic_audit(self):
        form=self.form();row,changed=save_observation(self.db,self.fx.admin_id,self.eid,form);self.db.commit()
        rid=row.id
        self.assertTrue(changed)
        _,changed=save_observation(self.db,self.fx.admin_id,self.eid,form);self.db.commit()
        self.assertFalse(changed);self.assertEqual(1,self.db.query(UserActivity).filter_by(action="geography.confirm").count())
        self.db.get(ArticleCitation,self.cid).pages="22";self.db.commit()
        self.assertEqual([],public_observations(self.db)[0])
        with self.assertRaises(ReviewConflict):save_observation(self.db,self.fx.admin_id,self.eid,form,rid)
        self.db.rollback()
        row,changed=save_observation(self.db,self.fx.admin_id,self.eid,self.form(expected_version=1),rid);self.db.commit();self.assertEqual(2,row.version)
        self.db.get(Article,self.aid).status="draft";self.db.commit()
        self.assertEqual([],public_observations(self.db)[0])
        self.assertNotIn("Датированная точка",self.map_soup().text)
        self.assertTrue(withdraw_observation(self.db,self.fx.admin_id,self.eid,rid,2));self.db.commit()
        self.assertEqual(1,self.db.query(UserActivity).filter_by(action="geography.withdraw").count())
        self.db.get(Article,self.aid).status="published";self.db.commit()
        self.assertEqual([],public_observations(self.db)[0])
    def test_existing_admin_entry_acl_form_and_filters(self):
        self.fx._login_as(self.fx.editor_id)
        self.assertNotEqual(200,self.client.get(self.url).status_code)
        self.assertNotEqual(200,self.client.post(self.url,data=self.form()).status_code)
        self.assertEqual(0,self.db.query(HistoricalGeographyObservation).count())
        self.fx._login_as(self.fx.admin_id)
        index=self.client.get(self.fx._url("admin.historical_map"))
        self.assertIn(self.url,index.get_data(as_text=True))
        self.assertEqual("private, no-store",self.client.get(self.url).headers["Cache-Control"])
        self.assertIn("Выбрана:".encode(),self.client.get(self.url,query_string={"citation_id":self.cid}).data)
        res=self.client.post(self.url,data=self.form())
        self.assertEqual(302,res.status_code)
        self.assertEqual(1,self.db.query(HistoricalGeographyObservation).count())
