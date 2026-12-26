"""Synthetic documented map overlay; no real geography or external services."""
from io import BytesIO
from math import asinh,atan,degrees,radians,sinh,tan
from unittest import TestCase
from bs4 import BeautifulSoup
from PIL import Image,ImageDraw
from werkzeug.datastructures import MultiDict
import json
from components.models import ArchivePage,Article,ArticleCitation,HistoricalGeographyObservation,HistoricalMapCalibration,ResearchSource,UserActivity
from services.archive_pages import replace_page_scan,change_page_visibility
from services.dictionary import citation_token
from services.geography_observations import save_observation,withdraw_observation
from services.map_calibration import fit_calibration,ROLES,save_calibration,public_calibrations
from services.research_review import ReviewConflict
from test_parish_history import seed
import test_admin_runtime_routes as fixtures

WIDTH,HEIGHT=400,320
def synthetic_map():
    image=Image.new("RGB",(WIDTH,HEIGHT),"#f1e4bf");d=ImageDraw.Draw(image)
    for x in range(0,WIDTH,40):d.line((x,0,x,HEIGHT),fill="#8b8064")
    for y in range(0,HEIGHT,40):d.line((0,y,WIDTH,y),fill="#8b8064")
    for x,y in ((40,32),(360,288),(360,32),(40,288)):
        d.ellipse((x-5,y-5,x+5,y+5),fill="#b52329")
    d.rectangle((95,120,305,178),fill="#f7ecd0",outline="#594b39")
    d.text((112,133),"SYNTHETIC MAP",fill="#342b23")
    d.text((120,150),"NOT HISTORICAL DATA",fill="#342b23")
    buffer=BytesIO();image.save(buffer,format="PNG");return buffer.getvalue()


def _coord(x,y):
    # Defined independently: the synthetic raster covers a square pixel grid
    # at 100 projected metres per pixel, starting at an invented origin.
    radius=6378137.0
    mx=radius*radians(38.9)+100*x
    my=radius*asinh(tan(radians(51.5)))-100*y
    return degrees(atan(sinh(my/radius))),degrees(mx/radius)


def fixture_controls():
    points=[]
    for i,(x,y) in enumerate(((40,32),(360,288),(360,32),(40,288))):
        lat,lon=_coord(x,y)
        points.append(dict(x=x,y=y,lat=lat,lon=lon,reference=f"Контрольный синтетический ориентир {i+1}, учебная сетка"))
    return points


def prepare_map(db,ids,year=1901):
    page=db.get(ArchivePage,ids["page"])
    replace_page_scan(db,ids["actor"],ids["source"],page.id,expected_revision=page.revision,
        reason="Учебный растр геопривязки",stream=BytesIO(synthetic_map()))
    db.commit()
    page=db.get(ArchivePage,ids["page"])
    change_page_visibility(db,ids["actor"],ids["source"],page.id,public=True,expected_revision=page.revision);db.commit()
    citation=db.get(ArticleCitation,ids["citation"])
    form=MultiDict(dict(kind="historical_map",label="Учебная калиброванная карта",start_year=year,end_year=year,
        precision="approximate",citation_id=citation.id,citation_token=citation_token(citation,citation.article,citation.source),
        expected_version=0,map_page_id=page.id,map_page_revision=page.revision,map_page_sha256=page.sha256))
    row,_=save_observation(db,ids["actor"],ids["church"],form);db.commit()
    return row.id,form


def form_for(obs_version=1,cal_version=0,controls=None,**extra):
    controls=controls or fixture_controls()
    data=dict(action="calibrate",observation_version=obs_version,calibration_version=cal_version,
        uncertainty_m="20",basis="Учебная сетка, документированная проверка четырёх ориентиров",confirm_north_up="yes")
    for role,point in zip(ROLES,controls):
        for key,value in point.items():data[f"{role}_{key}"]=str(value)
    return MultiDict(data|extra)


class MapFitTests(TestCase):
    def test_exact_grid_and_independent_control(self):
        fit=fit_calibration(WIDTH,HEIGHT,fixture_controls(),20)
        nw=_coord(0,0);se=_coord(WIDTH,HEIGHT)
        for actual,expected in zip((fit["north"],fit["west"],fit["south"],fit["east"]),(*nw,*se)):
            self.assertAlmostEqual(expected,actual,places=7)
        self.assertLess(fit["residual_m"],.0001)
        for index,key,value in ((2,"lat",51.8),(3,"lon",39.4),(0,"x",200),(1,"lon",38.8),(2,"x",float("nan")),(2,"reference",""),(2,"lon",181)):
            controls=fixture_controls();controls[index][key]=value
            with self.subTest(index=index,key=key),self.assertRaises(ValueError):
                fit_calibration(WIDTH,HEIGHT,controls,20)
        for uncertainty in (0,6000,float("inf")):
            with self.assertRaises(ValueError):fit_calibration(WIDTH,HEIGHT,fixture_controls(),uncertainty)
        with self.assertRaises(ValueError):fit_calibration(40,40,fixture_controls(),20)


class MapCalibrationTests(TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp()
        self.db=self.fx.db;self.client=self.fx.client
        self.ids=seed(self.db,self.fx.admin,self.fx.article);self.db.commit()
        self.oid,self.obs_form=prepare_map(self.db,self.ids)
        self.url=self.fx._url("admin.geography_observation",entity_id=self.ids["church"],observation_id=self.oid)
        self.map=self.fx._url("public.historical_map")
    def tearDown(self):self.fx.tearDown()
    def soup(self,**params):
        r=self.client.get(self.map,query_string=params)
        self.assertEqual(200,r.status_code)
        return r,BeautifulSoup(r.data,"html.parser")
    def calibrate(self,form=None):
        r=self.client.post(self.url,data=form or form_for());self.assertEqual(302,r.status_code,r.get_data(as_text=True)[-900:]);return self.db.query(HistoricalMapCalibration).order_by(HistoricalMapCalibration.id.desc()).first()
    def public_layer(self):
        r,s=self.soup(year_from=1901,year_to=1901)
        self.assertEqual("noindex, follow",r.headers["X-Robots-Tag"])
        self.assertEqual("noindex, follow",s.select_one('meta[name=robots]')["content"])
        self.assertTrue(s.select_one('link[rel=canonical]')["href"].endswith("/map"))
        return json.loads(s.select_one("#historical-overlay-data").text)[0]
    def test_acl_explicit_period_exact_scan_and_revision(self):
        self.fx._login_as(self.fx.editor_id)
        self.assertNotEqual(200,self.client.get(self.url).status_code)
        denied=self.client.post(self.url,data=form_for());self.assertNotEqual(200,denied.status_code)
        self.assertEqual(0,self.db.query(HistoricalMapCalibration).count())
        self.fx._login_as(self.fx.admin_id)
        self.assertIn("Проверенная геопривязка карты".encode(),self.client.get(self.url).data)
        row=self.calibrate();cid=row.id
        self.calibrate(form_for(cal_version=1))
        self.assertEqual(1,self.db.query(HistoricalMapCalibration).count())
        self.assertEqual(1,self.db.query(UserActivity).filter_by(action="geography.calibration_confirm").count())
        layer=self.public_layer()
        self.assertEqual("Учебная калиброванная карта",layer["label"])
        self.assertEqual("1901",layer["period"])
        self.assertEqual(20,layer["uncertainty"])
        image=self.client.get(layer["image_url"]);self.assertEqual(200,image.status_code)
        self.assertEqual(synthetic_map(),image.data)
        self.assertEqual("private, no-store",image.headers["Cache-Control"])
        self.assertEqual("noindex, nofollow",image.headers["X-Robots-Tag"])
        for params in ({},{"year_from":1901},{"year_from":1902,"year_to":1902}):
            self.assertIsNone(self.soup(**params)[1].select_one("#historical-overlay-data"))
        r,s=self.soup()
        self.assertNotIn("noindex",s.select_one('meta[name=robots]')["content"])
        self.assertIn("Открыть точный оригинал карты",s.text)
        self.assertEqual(409,self.client.post(self.url,data=form_for()).status_code)
        self.assertEqual(409,self.client.post(self.url,data=form_for(cal_version=1,confirm_north_up="")).status_code)
        self.calibrate(form_for(cal_version=1,uncertainty_m="30"))
        self.assertEqual(2,self.db.query(HistoricalMapCalibration).count())
        self.assertFalse(self.db.get(HistoricalMapCalibration,cid,populate_existing=True).active)
        self.assertEqual(404,self.client.get(layer["image_url"]).status_code)
        layer2=self.public_layer()
        self.assertEqual(302,self.client.post(self.url,data=dict(action="withdraw_calibration",observation_version=1,calibration_version=2)).status_code)
        self.assertIsNone(self.soup(year_from=1901,year_to=1901)[1].select_one("#historical-overlay-data"))
        self.assertEqual(404,self.client.get(layer2["image_url"]).status_code)
        self.assertEqual(200,self.client.get(layer2["map_url"]).status_code)
    def test_live_citation_and_origin_fail_closed(self):
        self.calibrate();layer=self.public_layer()
        self.db.get(ArticleCitation,self.ids["citation"]).note="Изменённое основание";self.db.commit()
        self.assertEqual(404,self.client.get(layer["image_url"]).status_code)
        self.assertIsNone(self.soup(year_from=1901,year_to=1901)[1].select_one("#historical-overlay-data"))
        self.assertEqual(409,self.client.post(self.url,data=form_for(cal_version=1)).status_code)
        citation=self.db.get(ArticleCitation,self.ids["citation"]);self.obs_form["citation_token"]=citation_token(citation,citation.article,citation.source);self.obs_form["expected_version"]=1
        obs,_=save_observation(self.db,self.ids["actor"],self.ids["church"],self.obs_form,self.oid);self.db.commit()
        self.assertEqual(2,obs.version)
        self.assertIsNone(self.soup(year_from=1901,year_to=1901)[1].select_one("#historical-overlay-data"))
        self.calibrate(form_for(obs_version=2))
        layer2=self.public_layer()
        page=self.db.get(ArchivePage,self.ids["page"])
        change_page_visibility(self.db,self.ids["actor"],self.ids["source"],page.id,public=False,expected_revision=page.revision);self.db.commit()
        self.assertEqual(404,self.client.get(layer2["image_url"]).status_code)
        self.assertEqual(404,self.client.get(layer2["map_url"]).status_code)
        self.assertIsNone(self.soup(year_from=1901,year_to=1901)[1].select_one("#historical-overlay-data"))
