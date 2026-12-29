"""A05: реальная форма/HTTP, научная оценка и временная выборка."""
import os
import json
from io import BytesIO
from hashlib import sha256
from time import perf_counter
from PIL import Image
import unittest
from contextlib import ExitStack
from uuid import uuid4
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import url_for
from sqlalchemy import select, func, event as sa_event
from sqlalchemy.orm import Session

from app import create_app
from setting import config
from services.indexnow import capture_assertion_pages, changed_public_urls
from services.public_historical_assertions import get_public_article_assertions
from database import engine
from components.models import (Article, ArticleProfile, ArticleCitation, HistoricalEntity,
    HistoricalEvent, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEventParticipant, AssertionEvidence, ArchivePage, ResearchSource, User)
from services.parish_history import public_parish_history, MAX_EVENTS, MAX_ROSTER_FACTS
import test_admin_runtime_routes as admin_routes


def seed(db, actor, article, *, legacy_archive=False):
    suffix = uuid4().hex[:12]
    church = HistoricalEntity(kind="church", canonical_name="Учебный приход", slug="parish-" + suffix,
                              primary_article=article)
    article.profile = ArticleProfile(kind="temple", entity=church)
    def entity(kind, name, status):
        a=Article(title=name, slug=uuid4().hex, status=status, content="<p>Учебная запись</p>", author=actor)
        e=HistoricalEntity(kind=kind, canonical_name=name, slug=uuid4().hex,primary_article=a)
        a.profile=ArticleProfile(kind="person" if kind=="person" else "temple",entity=e)
        db.add(e); return e
    person=entity("person","Учебный настоятель", "published")
    other=entity("church","Приписной учебный храм", "published")
    hidden=entity("person","НЕПУБЛИЧНАЯ ПЕРСОНА", "draft")
    source=ResearchSource(title="Учебная клировая ведомость",source_type="archive",fingerprint=uuid4().hex*2)
    citation=ArticleCitation(article=article,source=source,pages="42")
    buffer=BytesIO();Image.new("RGB", (40,30), (100,110,120)).save(buffer,format="PNG");scan=buffer.getvalue()
    if legacy_archive:
        from a025_acceptance_fixtures import seed_legacy_archive_page
        db.add_all([church, citation]);db.flush()
        page=seed_legacy_archive_page(db, actor.id, source.id, locator="42", position=1,
                                      stream=BytesIO(scan), public=True)
    else:
        page=ArchivePage(source=source,locator="С. 42",position=1,width=40,height=30,media_type="image/png",
                        byte_size=len(scan),sha256=sha256(scan).hexdigest(),scan_data=scan,is_public=True)
        db.add_all([church, citation,page]);db.flush()
    return dict(church=church.id, slug=church.slug,person=person.id, other=other.id, hidden=hidden.id,
                citation=citation.id,source=source.id,page=page.id,article=article.id, actor=actor.id, username=actor.username)


def exercise(case, db, client, app, ids):
    with app.test_request_context("/"):
        command_url=url_for("admin.article_research_suggestions")
        public_url=url_for("public.church_detail",entity_slug=ids['slug'])
    def command(op,expected=200,**fields):
        response=client.post(command_url,json=dict(mode="historical",article_id=ids['article'],operation=op,**fields))
        case.assertEqual(response.status_code,expected,response.get_json())
        return response.get_json()
    def card(year=1901):
        response=client.get(public_url+f"?year={year}")
        case.assertEqual(response.status_code,200)
        return BeautifulSoup(response.data,"html.parser").select_one('.parish-history').get_text(' ',strip=True)
    def group(title):
        state=command("group",entity_id=ids['church'],assertion_type="parish_history",fact_key=title)
        return next(g for g in state['groups'] if g['fact_key']==title)
    def variant(g,title,kind,year=1901,qualifier="exact",end_year=None,**extra):
        data=dict(event_type=kind,title=title,description=title+" — свидетельство",article_citation_id=ids['citation'],
                  date=dict(date_qualifier=qualifier,start_year=year,end_year=end_year),**extra)
        state=command("parish_variant",group_id=g['id'],expected_version=g['editor_version'],event=data)
        return next(v for v in state['groups'] if v['id']==g['id'])
    def review(g,status="confirmed",public=True):
        a=g['assertions'][-1]
        state=command("review",group_id=g['id'],expected_version=g['editor_version'],assertion_id=a['id'],
                      status=status,public=public,primary=False,reason="Источники проверены",evidence_ids=[e['id'] for e in a['evidence']])
        return next(v for v in state['groups'] if v['id']==g['id'])
    initial=db.get(Article,ids['article']).content
    member=dict(person_id=ids['person'],role="rector")
    active=variant(group("Период"),"СЛУЖЕНИЕ-1900-1903","parish_service_period",year=1900,qualifier="between",end_year=1903,**member)
    case.assertNotIn("СЛУЖЕНИЕ-1900-1903",card())
    def snapshot(group_id):
        with app.test_request_context("/"), patch.object(config,"INDEXNOW_KEY","synthetic-indexnow-test-key"):
            return capture_assertion_pages(db,group_id)
    before=snapshot(active['id'])
    active=review(active)
    after=snapshot(active['id'])
    case.assertIsNotNone(before);case.assertIsNotNone(after)
    case.assertTrue(any(url.endswith(public_url) for url in changed_public_urls(before,after)))
    # Другие потребители универсальной проекции остаются совместимы.
    case.assertTrue(any(g.label == 'История прихода' for g in get_public_article_assertions(db,ids['article'])))
    page=BeautifulSoup(client.get(public_url+"?year=1901").data,"html.parser")
    case.assertIsNone(page.select_one('section[aria-labelledby="historical-assertions-heading"]'))
    schema=json.loads(page.select_one('script[type="application/ld+json"]').string)
    case.assertTrue(any('Учебная клировая ведомость' in c['name'] for c in schema['mainEntityOfPage']['citation']))
    case.assertIn("СЛУЖЕНИЕ-1900-1903",card())
    case.assertIn("Учебный настоятель — Настоятель",card())
    case.assertNotIn("СЛУЖЕНИЕ-1900-1903",card(1904))
    # Идемпотентность и устаревшие формы.
    count=db.scalar(select(func.count(HistoricalEvent.id)))
    active=variant(active,"СЛУЖЕНИЕ-1900-1903","parish_service_period",year=1900,qualifier="between",end_year=1903,**member)
    case.assertEqual(db.scalar(select(func.count(HistoricalEvent.id))),count)
    command("parish_variant",expected=409,group_id=active['id'],expected_version=1,event={})
    for kind in ("parish_appointment","parish_service","parish_transfer","parish_construction","parish_dedication",
                 "parish_affiliation","parish_school","parish_population","parish_photo"):
        extra=member.copy() if kind in {"parish_appointment","parish_service","parish_transfer"} else {}
        if kind in {"parish_transfer","parish_affiliation"}:
            extra.update(related_church_id=ids['other'],related_role="transfer_from" if kind=="parish_transfer" else "affiliated_church")
        row=review(variant(group(kind),kind+"-маркер",kind,**extra))
        case.assertIn(kind+"-маркер",card())
    with app.test_request_context("/"):
        photo_url=url_for("public.archive_page_image",source_id=ids["source"],page_id=ids["page"])
    case.assertTrue(photo_url.encode() in client.get(public_url+"?year=1901").data)
    case.assertEqual(client.get(photo_url).status_code,200)
    db.get(ArchivePage,ids["page"]).is_public=False;db.commit()
    case.assertNotIn(photo_url.encode(),client.get(public_url+"?year=1901").data)
    case.assertEqual(client.get(photo_url).status_code,404)
    data=public_parish_history(db,ids['church'],1901)
    case.assertEqual(sum(r['roster'] for r in data['entries']),2)
    case.assertEqual(len(data['roster']),1)
    case.assertEqual(len(data['roster'][0]['entries']),2)
    case.assertNotIn("parish_appointment-маркер",[r['title'] for r in data['entries'] if r['roster']])
    uncertain=review(variant(group("Около"),"ПРИБЛИЗИТЕЛЬНО","parish_service",qualifier="circa",**member))
    hidden=review(variant(group("Закрытая персона"),"ЗАКРЫТЫЙ МАРКЕР","parish_service",person_id=ids['hidden'],role="priest"))
    case.assertIn("ПРИБЛИЗИТЕЛЬНО",card());case.assertNotIn("ЗАКРЫТЫЙ МАРКЕР",card())
    case.assertFalse(next(r for r in public_parish_history(db,ids['church'],1901)['entries'] if r['title']=="ПРИБЛИЗИТЕЛЬНО")['roster'])
    # Дополнительная дата в той же группе не должна разрешать противоречие.
    active=review(variant(active,"ДРУГОЙ-ПЕРИОД","parish_service_period",year=1910,qualifier="between",end_year=1911,**member),status="tentative")
    result=next(r for r in public_parish_history(db,ids['church'],1901)['entries'] if r['title']=="СЛУЖЕНИЕ-1900-1903")
    case.assertTrue(result['conflict']);case.assertFalse(result['roster'])
    # Смена источника/публичности — без пересохранения статьи и без замены закрытой ссылки.
    db.get(Article,ids['article']).status="draft";db.commit()
    case.assertEqual(client.get(public_url).status_code,404)
    db.get(Article,ids['article']).status="published";db.commit()
    case.assertIn("СЛУЖЕНИЕ-1900-1903",card())
    def measured(year):
        queries=[]
        conn=db.connection()
        def observe(*args): queries.append(args[2])
        sa_event.listen(conn,"before_cursor_execute",observe)
        start=perf_counter()
        try: result=public_parish_history(db,ids['church'],year)
        finally: sa_event.remove(conn,"before_cursor_execute",observe)
        return result,len(queries),round((perf_counter()-start)*1000,2)
    small,small_sql,small_ms=measured(1901)
    case.assertFalse(small['roster_truncated'])
    def bulk(kind,title,year,qualifier="exact",month=None,group=None,clergy=False):
        if group is None:
            group=HistoricalAssertionGroup(entity_id=ids['church'],assertion_type='parish_history',fact_key=title)
        event=HistoricalEvent(event_type=kind,title=title,description='Учебная запись',date_qualifier=qualifier,
                              start_year=year,start_month=month,origin_article_id=ids['article'])
        event.participants=[HistoricalEventParticipant(entity_id=ids['church'],role='parish')]
        if clergy: event.participants.append(HistoricalEventParticipant(entity_id=ids['person'],role='rector'))
        assertion=HistoricalAssertion(group=group,value_kind='event',event=event,value_text=title,
            origin_article_id=ids['article'],status='confirmed',is_public=True)
        assertion.evidence=[AssertionEvidence(source_id=ids['source'],article_citation_id=ids['citation'],citation_scope='article',character='supports')]
        db.add(assertion)
    # Без года точные свидетельства должны опережать более ранние неточные
    # и неизвестные даты даже при переполнении лимита. Порядок стабилен при равенстве дат.
    older=HistoricalAssertionGroup(entity_id=ids['church'],assertion_type='parish_history',fact_key='Другие годы')
    for i in range(MAX_EVENTS+5):
        bulk('parish_school',f'ДАТИРОВАНО-{i:03d}',1800,group=older)
        bulk('parish_school',f'ПРИБЛИЗИТЕЛЬНО-{i:03d}',1700,qualifier='circa',group=older)
    bulk('parish_school','НЕИЗВЕСТНАЯ ДАТА',None,qualifier='unknown',group=older)
    db.commit()
    all_years=public_parish_history(db,ids['church']);case.assertTrue(all_years['truncated'])
    case.assertEqual([r['title'] for r in all_years['entries']],[f'ДАТИРОВАНО-{i:03d}' for i in range(MAX_EVENTS)])
    case.assertEqual([r['id'] for r in all_years['entries']], [r['id'] for r in public_parish_history(db,ids['church'])['entries']])
    # Большая хронология того же года не вытесняет редкое свидетельство причта.
    specific=public_parish_history(db,ids['church'],1901);case.assertTrue(specific['truncated'])  # неопределённые события также видимы
    case.assertFalse(any(r['title'].startswith('ДАТИРОВАНО-') for r in specific['entries']))
    same_year=HistoricalAssertionGroup(entity_id=ids['church'],assertion_type='parish_history',fact_key='События за год')
    for i in range(MAX_EVENTS+5): bulk('parish_school',f'Школа {i:03d}',1901,group=same_year)
    bulk('parish_service','ПОЗДНЕЕ-СЛУЖЕНИЕ',1901,month=12,clergy=True)
    db.commit()
    specific,large_sql,large_ms=measured(1901)
    case.assertTrue(specific['truncated']);case.assertFalse(specific['roster_truncated'])
    case.assertEqual(len(specific['entries']),MAX_EVENTS)
    case.assertNotIn('ПОЗДНЕЕ-СЛУЖЕНИЕ',[r['title'] for r in specific['entries']])
    clergy_entries=[e for member in specific['roster'] for e in member['entries']]
    late=next(r for r in clergy_entries if r['title']=='ПОЗДНЕЕ-СЛУЖЕНИЕ')
    case.assertFalse(late['in_timeline']);case.assertTrue(late['sources'])
    case.assertNotIn('СЛУЖЕНИЕ-1900-1903',[r['title'] for r in clergy_entries])  # конкурирующая версия за 1910
    case.assertNotIn('ЗАКРЫТЫЙ МАРКЕР',[r['title'] for r in clergy_entries])
    # Даже со свидетельством за пределами хронологии ссылка ведёт к доступному основанию.
    html=BeautifulSoup(client.get(public_url+'?year=1901').data,'html.parser')
    case.assertEqual(len(html.select('.parish-history .historical-timeline__item')),MAX_EVENTS)
    generic=html.select_one('section[aria-labelledby="historical-assertions-heading"]')
    case.assertIsNone(generic)  # нет второго, неограниченного вывода приходских вариантов
    case.assertNotIn('ПОЗДНЕЕ-СЛУЖЕНИЕ', html.get_text(' ',strip=True))
    case.assertIn('Учебный настоятель — Настоятель',html.select_one('.parish-history').get_text(' ',strip=True))
    roster_html=html.select_one('.parish-history__roster')
    with app.test_request_context('/'):
        source_url=url_for('public.source_detail',source_id=ids['source'])
    case.assertIsNotNone(roster_html.select_one(f'a[href="{source_url}"]'))
    for link in roster_html.select('a[href^="#parish-event-"]'):
        case.assertIsNotNone(html.select_one(link['href']))
    # Превышение собственного лимита причта ограничивается отдельно, с явной
    # неполнотой, не маскируя ни одну выборку полной статистикой.
    for i in range(MAX_ROSTER_FACTS+1):
        bulk('parish_service',f'Член причта {i:03d}',1901,month=11,clergy=True)
    db.commit()
    capped,cap_sql,cap_ms=measured(1901)
    case.assertTrue(capped['truncated']);case.assertTrue(capped['roster_truncated'])
    facts=[e['id'] for member in capped['roster'] for e in member['entries']]
    case.assertEqual(len(facts),MAX_ROSTER_FACTS)
    case.assertEqual(facts,[e['id'] for member in public_parish_history(db,ids['church'],1901)['roster'] for e in member['entries']])
    case.assertIn('Перечень причта неполон',card())
    case.assertLessEqual(large_sql,small_sql+3)
    case.assertLessEqual(cap_sql,small_sql+3)
    print(f'A05_BOUND_SQL small={small_sql}/{small_ms}ms timeline={large_sql}/{large_ms}ms roster_cap={cap_sql}/{cap_ms}ms',flush=True)
    before=snapshot(active['id'])
    db.delete(db.get(ArticleCitation,ids['citation']));db.commit()
    case.assertNotIn("СЛУЖЕНИЕ-1900-1903",card())
    after=snapshot(active['id'])
    case.assertTrue(any(url.endswith(public_url) for url in changed_public_urls(before,after)))
    page=BeautifulSoup(client.get(public_url+"?year=1901").data,"html.parser")
    schema=json.loads(page.select_one('script[type="application/ld+json"]').string)
    case.assertNotIn("citation",schema["mainEntityOfPage"])
    case.assertEqual(db.get(Article,ids['article']).content,initial)


class ParishHistoryHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_routes.AdminRuntimeRouteTests.setUpClass()
    def setUp(self):
        self.fixture=admin_routes.AdminRuntimeRouteTests(methodName="test_dashboard_and_major_admin_lists_render_with_sqlite_data")
        self.fixture.setUp()
    def tearDown(self): self.fixture.tearDown()
    def test_create_review_and_public_year(self):
        f=self.fixture;ids=seed(f.db,f.admin,f.article);f.db.commit()
        exercise(self,f.db,f.client,f.app,ids)


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1", "requires isolated PostgreSQL")
class ParishHistoryPostgresTests(unittest.TestCase):
    def test_parish_workflow(self):
        app=create_app();app.config.update(TESTING=True,WTF_CSRF_ENABLED=False)
        nonce=uuid4().hex
        with Session(engine,expire_on_commit=False) as db, ExitStack() as stack:
            actor=User.create_user(db,"parish-"+nonce,nonce+"@example.test","synthetic-test-password",role="admin")
            article=Article(title="Учебный храм",slug=nonce,status="published",content="<p>Без изменений</p>",author=actor)
            db.add(article);db.flush();ids=seed(db,actor,article);db.commit()
            stack.enter_context(patch("components.decorators.db.db_session",db))
            stack.enter_context(patch("components.decorators.auth.db_session",db))
            client=app.test_client()
            with client.session_transaction() as session: session['user_id']=actor.id
            exercise(self,db,client,app,ids)
