"""Calendar conversion and public scientific date projection."""
from datetime import date
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from bs4 import BeautifulSoup
from services.calendar_dates import to_gregorian,to_julian,parse_calendar_day
from services.historical_calendar import calendar_day
from components.models import AssertionEvidence, HistoricalEvent,HistoricalEventParticipant
import test_public_historical_assertions as facts


class CalendarDatesTests(unittest.TestCase):
    def test_exact_conversions_centuries_year_crossing_and_leap(self):
        for parts,civil in (
            ((1582,10,4),date(1582,10,14)),((1700,2,29),date(1700,3,11)),
            ((1800,3,1),date(1800,3,13)),((1900,1,1),date(1900,1,13)),
            ((1900,2,29),date(1900,3,13)),((1900,3,1),date(1900,3,14)),
            ((2025,12,25),date(2026,1,7)),((2100,3,1),date(2100,3,15))):
            self.assertEqual(civil,to_gregorian(*parts,"julian"))
            self.assertEqual(parts,to_julian(civil))
        self.assertEqual(date(2000,2,29),parse_calendar_day("2000-02-29","gregorian"))
        for raw,style in (("1900-02-29","gregorian"),("1901-02-29","julian"),
                          ("2026-02-30","julian"),("2026-01","gregorian"),
                          ("0000-01-01","julian"),("2026-01-01","unknown")):
            with self.assertRaises(ValueError):
                parse_calendar_day(raw,style)


class HistoricalCalendarTests(unittest.TestCase):
    def setUp(self):
        self.fixture=facts.PublicHistoricalAssertionsTests()
        self.fixture.setUpClass();self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db=self.fixture.db

    def claim(self, *, kind="ordination", year=1900,month=1,day=1,style="julian",group=None,
              qualifier="exact",status="confirmed",public=True,**kw):
        g=group or self.fixture._group(kind=kind)
        return self.fixture._assertion(None,group=g,kind="date",status=status,public=public,
            date_qualifier=qualifier,start_year=year,start_month=month,start_day=day,
            calendar_style=style,**kw)

    def test_historical_anniversary_not_current_offset_and_fixed_feast(self):
        appointment=self.claim(kind="appointment")
        feast=self.claim(kind="church_feast",year=1900,month=12,day=25)
        self.claim(kind="consecration",year=1900,month=1,day=None)
        self.claim(kind="jubilee",year=1900,month=1,day=1,qualifier="circa")
        self.claim(kind="ordination",year=1900,month=1,day=1,style=None)
        self.db.commit()
        result=calendar_day(self.db,date(2026,1,13))
        self.assertEqual(["Назначение"],[row.label for row in result.entries])
        row=result.entries[0]
        self.assertEqual(("1900-01-01","1900-01-13",126),(row.old_style,row.new_style,row.anniversary))
        self.assertFalse(calendar_day(self.db,date(2026,1,14)).entries)
        self.assertEqual("Церковная дата",calendar_day(self.db,date(2026,1,7)).entries[0].label)
        self.assertEqual("Церковная дата",calendar_day(self.db,date(2101,1,8)).entries[0].label)
        self.assertFalse(calendar_day(self.db,date(1899,1,6)).entries)
        self.assertFalse(calendar_day(self.db,date(1900,1,7)).entries)
        self.assertEqual("Церковная дата",calendar_day(self.db,date(1901,1,7)).entries[0].label)
        literal=calendar_day(self.db,date(2026,1,1)).literal_dates
        self.assertEqual(1,len(literal));self.assertIsNone(literal[0].new_style)
        self.assertIsNone(literal[0].anniversary)

    def test_live_evidence_conflicts_and_private_rows_before_day_selection(self):
        exact=self.claim()
        self.claim(group=exact.group,year=1900,month=2,day=1,status="disputed")
        hidden=self.claim(kind="jubilee",public=False)
        self.claim(kind="appointment",origin=self.fixture.fixture.draft)
        good=self.claim(kind="consecration")
        opposing=self.fixture._source("Опровергающее свидетельство")
        cite=self.fixture._cite(self.fixture.fixture.orphan,opposing)
        self.db.add(AssertionEvidence(assertion_id=good.id,source_id=opposing.id,
            article_citation_id=cite.id,character="refutes"))
        self.db.commit()
        rows=calendar_day(self.db,date(2026,1,13)).entries
        self.assertEqual(["Освящение"],[x.label for x in rows])
        self.assertEqual(1,len(rows[0].sources))
        self.assertNotIn("Опровергающее",rows[0].sources[0].reference)
        self.fixture.citation.article.status="draft";self.db.commit()
        self.assertFalse(calendar_day(self.db,date(2026,1,13)).entries)


    def test_nonmatching_julian_years_and_stale_evidence_do_not_consume_cap(self):
        good=self.claim(kind="ordination",year=1900,month=1,day=1)
        for _ in range(5):
            self.claim(kind="appointment",year=1800,month=1,day=1)
            stale=self.claim(kind="consecration",year=1900,month=1,day=1,source=None)
        self.db.commit()
        with patch("services.historical_calendar.MAX_GROUPS",1):
            result=calendar_day(self.db,date(2026,1,13))
        self.assertFalse(result.incomplete)
        self.assertEqual(["Рукоположение"],[v.label for v in result.entries])

    def test_existing_confirmed_event_literal_only_and_route(self):
        g=self.fixture._group(kind="ordination")
        e=HistoricalEvent(event_type="ordination",title="Рукоположение из источника",
            date_qualifier="exact",start_year=1900,start_month=1,start_day=13,
            origin_article_id=self.fixture.article.id)
        self.db.add(e);self.db.flush()
        self.db.add(HistoricalEventParticipant(event_id=e.id,entity_id=self.fixture.entity.id))
        self.fixture._assertion(e.title,group=g,kind="event",event_id=e.id)
        self.db.commit()
        result=calendar_day(self.db,date(2026,1,13))
        self.assertFalse(result.entries);self.assertEqual(1,len(result.literal_dates))
        self.assertEqual(e.title,result.literal_dates[0].title)
        f=self.fixture.fixture
        route=f._url("public.calendar")
        response=f._get(route,query_string={"date":"2025-12-31","style":"julian"})
        self.assertEqual(200,response.status_code,response.data[:200])
        body=response.get_data(as_text=True)
        self.assertIn("Рукоположение из источника",body)
        self.assertIn("2026-01-13",body)
        self.assertIn("noindex, follow",body)
        self.assertNotIn("ЗАКРЫТАЯ-ЦИТАТА",body)
        self.assertEqual(400,f._get(route,query_string={"date":"1900-02-29","style":"gregorian"}).status_code)
        self.assertEqual(200,f._get(route).status_code)
        self.assertEqual(200,f._get(f._url("public.home")).status_code)


    def test_adjacent_links_preserve_calendar_style_and_date(self):
        f=self.fixture.fixture
        route=f._url("public.calendar")

        def page(raw,style):
            response=f._get(route,query_string={"date":raw,"style":style})
            self.assertEqual(200,response.status_code,response.data[:200])
            body=BeautifulSoup(response.data,"html.parser")
            self.assertEqual(raw,body.select_one('input[name=date]')["value"])
            self.assertEqual(style,body.select_one('select[name=style] option[selected]')["value"])
            return body

        for style,start,expected_previous,expected_next in (
                ("julian","2025-12-31","2025-12-30","2026-01-01"),
                ("julian","1900-02-28","1900-02-27","1900-02-29"),
                ("julian","1900-02-29","1900-02-28","1900-03-01"),
                ("gregorian","1900-02-28","1900-02-27","1900-03-01")):
            with self.subTest(style=style,start=start):
                body=page(start,style)
                links=body.select('nav[aria-label="Соседние даты"] a')
                self.assertEqual(2,len(links))
                for link,expected in zip(links,(expected_previous,expected_next)):
                    url=urlsplit(link["href"])
                    query=parse_qs(url.query)
                    self.assertEqual(route,url.path)
                    self.assertEqual({"date":[expected],"style":[style]},query)
                    target=f._get(url.path,query_string={key:values[0] for key,values in query.items()})
                    self.assertEqual(200,target.status_code)
                    reached=BeautifulSoup(target.data,"html.parser")
                    self.assertEqual(expected,reached.select_one('input[name=date]')["value"])
                    self.assertEqual(style,reached.select_one('select[name=style] option[selected]')["value"])
                    civil=parse_calendar_day(expected,style).isoformat()
                    self.assertIn(civil+" — новый стиль",reached.select_one('[aria-label="Выбранная дата"]').get_text())

        for style in ("gregorian","julian"):
            for civil,present,absent in ((date.min,"Следующий день","Предыдущий день"),
                                         (date.max,"Предыдущий день","Следующий день")):
                raw=civil.isoformat() if style=="gregorian" else "%04d-%02d-%02d" % to_julian(civil)
                nav=page(raw,style).select_one('nav[aria-label="Соседние даты"]')
                self.assertIn(present,nav.get_text())
                self.assertNotIn(absent,nav.get_text())

class CalendarEditorHTTPTests(unittest.TestCase):
    def test_existing_ajax_editor_creates_reviewed_feast_and_revokes_it(self):
        import test_admin_runtime_routes as admin_routes
        from test_parish_history import seed
        from flask import url_for
        f=admin_routes.AdminRuntimeRouteTests()
        f.setUpClass();f.setUp();self.addCleanup(f.tearDown)
        ids=seed(f.db,f.admin,f.article);f.db.commit()
        command_url=f._url("admin.article_research_suggestions")
        def command(operation,**fields):
            response=f.client.post(command_url,json=dict(mode="historical",article_id=ids["article"],
                                                         operation=operation,**fields))
            self.assertEqual(200,response.status_code,response.get_json())
            return response.get_json()
        state=command("group",entity_id=ids["church"],assertion_type="church_feast",fact_key="Памятная дата")
        group=next(g for g in state["groups"] if g["fact_key"]=="Памятная дата")
        def refreshed(state):
            return next(g for g in state["groups"] if g["id"]==group["id"])
        group=refreshed(command("variant",group_id=group["id"],expected_version=group["editor_version"],
            value={"value_kind":"date","date":{"date_qualifier":"exact","start_year":1900,
                   "start_month":12,"start_day":25,"calendar_style":"julian"}}))
        assertion=group["assertions"][0]
        self.assertFalse(calendar_day(f.db,date(2026,1,7)).entries)
        group=refreshed(command("evidence",group_id=group["id"],expected_version=group["editor_version"],
            assertion_id=assertion["id"],evidence={"source_id":ids["source"],
                 "article_citation_id":ids["citation"],"character":"supports","locator":"42"}))
        assertion=group["assertions"][0]
        data=dict(group_id=group["id"],expected_version=group["editor_version"],assertion_id=assertion["id"],
                  status="confirmed",public=True,primary=False,reason="Проверено по оригиналу",
                  evidence_ids=[e["id"] for e in assertion["evidence"]])
        group=refreshed(command("review",**data))
        self.assertEqual(["Церковная дата"],[x.label for x in calendar_day(f.db,date(2026,1,7)).entries])
        data.update(expected_version=group["editor_version"],public=False,reason="Отзыв публикации")
        command("review",**data)
        self.assertFalse(calendar_day(f.db,date(2026,1,7)).entries)
