"""A05: реальная форма/HTTP, научная оценка и временная выборка."""
import os
from io import BytesIO
from hashlib import sha256
from PIL import Image
import unittest
from contextlib import ExitStack
from uuid import uuid4
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import url_for
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app import create_app
from database import engine
from components.models import (Article, ArticleProfile, ArticleCitation, HistoricalEntity,
    HistoricalEvent, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEventParticipant, AssertionEvidence, ArchivePage, ResearchSource, User)
from services.parish_history import public_parish_history
import test_admin_runtime_routes as admin_routes


def seed(db, actor, article):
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
    active=review(active)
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
    # Большой архив других лет: SQL ограничивает выборку после фильтра года.
    large=HistoricalAssertionGroup(entity_id=ids['church'],assertion_type='parish_history',fact_key='Предел')
    db.add(large);db.flush()
    for i in range(305):
        event=HistoricalEvent(event_type='parish_school',title=f'Школа {i}',description='Учебная запись',date_qualifier='exact',start_year=1800,origin_article_id=ids['article'])
        event.participants=[HistoricalEventParticipant(entity_id=ids['church'],role='parish')]
        variant=HistoricalAssertion(group=large,value_kind='event',event=event,value_text=event.title,
            origin_article_id=ids['article'],status='confirmed',is_public=True)
        variant.evidence=[AssertionEvidence(source_id=ids['source'],article_citation_id=ids['citation'],citation_scope='article',character='supports')]
        db.add(variant)
    db.commit()
    all_years=public_parish_history(db,ids['church']);case.assertTrue(all_years['truncated']);case.assertEqual(len(all_years['entries']),300)
    specific=public_parish_history(db,ids['church'],1901);case.assertFalse(specific['truncated']);case.assertIn('СЛУЖЕНИЕ-1900-1903',[r['title'] for r in specific['entries']])
    db.delete(db.get(ArticleCitation,ids['citation']));db.commit()
    case.assertNotIn("СЛУЖЕНИЕ-1900-1903",card())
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
