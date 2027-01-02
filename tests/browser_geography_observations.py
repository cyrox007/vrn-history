"""Actual A08.1 UI; official Leaflet assets intercepted locally, no live map services."""
import json
import os
from pathlib import Path
from urllib.parse import urljoin
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright
from werkzeug.datastructures import MultiDict
from components.models import (Article,ArticleCitation,ResearchSource,HistoricalEntity,HistoricalEntityGeography,User)
from components.models.research import ArticleProfile
from services.dictionary import citation_token
from services.geography_observations import save_observation
from database import SessionFactory
from browser_admin_settings_style import assert_settings_ui

def offline_leaflet_route(origin):
    leaflet=Path(os.environ["A08_LEAFLET_FIXTURE"])
    assert "Leaflet 1.9.4" in (leaflet/"leaflet.js").read_text()[:250]
    def route_request(route):
        url=route.request.url
        if url.startswith(origin+"/"):return route.continue_()
        if url=="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js":return route.fulfill(path=leaflet/"leaflet.js",content_type="application/javascript")
        if url=="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css":return route.fulfill(path=leaflet/"leaflet.css",content_type="text/css")
        return route.abort()
    return route_request


def check_geography_observations(app,origin,out):
    results=[]
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];password="synthetic-password"
            year=1855 if engine.name=="chromium" else 1955
            with SessionFactory() as db:
                admin=User.create_user(db,"geo-admin-"+uid,"geo-admin-"+uid+"@example.test",password,role="admin")
                article=Article(title="Историческое поселение "+uid,slug="geo-article-"+uid,status="published",content="<p>Синтетический текст.</p>",author_id=admin.id)
                entity=HistoricalEntity(kind="place",canonical_name="Поселение приёмки "+uid,slug="geo-place-"+uid,primary_article=article)
                article.profile=ArticleProfile(kind="article",entity=entity)
                entity.geography=HistoricalEntityGeography(latitude=52,longitude=40,label="Наследованная точка "+uid,precision="approximate")
                evidence=Article(title="Географическая карта "+uid,slug="geo-evidence-"+uid,status="published",content="<p>Синтетический картографический источник.</p>",author_id=admin.id)
                source=ResearchSource(title="Источник географии "+uid,source_type="archive",fingerprint=uuid4().hex)
                citation=ArticleCitation(source=source,article=evidence,pages="21")
                db.add_all([article,citation]);db.commit()
                entity_id,admin_id,citation_id,login=entity.id,admin.id,citation.id,admin.username
                basis=dict(citation_id=citation_id,citation_token=citation_token(citation,evidence,source),expected_version=0,start_year=str(year-5),end_year=str(year+5))
                save_observation(db,admin_id,entity_id,MultiDict(dict(basis,kind="diocese_boundary",label="Отрезок границы "+uid,
                    vertices="[[51,39],[51.1,39.2],[51.2,39.25]]",precision="approximate")))
                save_observation(db,admin_id,entity_id,MultiDict(dict(basis,kind="name",label="Старое название "+uid,precision="exact")))
                db.commit()
            with app.test_request_context("/"):
                login_path=url_for("auth.login");map_admin=url_for("admin.historical_map")
                observation_path=url_for("admin.geography_observation",entity_id=entity_id)
                map_path=url_for("public.historical_map")
            browser=engine.launch(headless=True)
            ctx=browser.new_context(viewport={"width":width,"height":920},has_touch=engine.name=="chromium")
            nojs=browser.new_context(viewport={"width":width,"height":920},java_script_enabled=False)
            for c in (ctx,nojs):c.route("**/*",offline_leaflet_route(origin))
            try:
                admin=ctx.new_page();admin.goto(urljoin(origin,login_path),wait_until="domcontentloaded")
                admin.locator('input[name="username_or_email"]').fill(login);admin.locator('input[name="password"]').fill(password)
                with admin.expect_navigation():admin.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                admin.goto(urljoin(origin,map_admin),wait_until="domcontentloaded")
                admin.locator('a[href="'+observation_path+'"]').click()
                assert_settings_ui(admin,expect_lists=True,expect_header_action=True)
                admin.locator('input[name="q"]').fill("Географическая карта "+uid)
                admin.get_by_role("button",name="Найти ссылку").click()
                admin.get_by_role("link",name="Выбрать: Географическая карта "+uid,exact=False).click()
                admin.locator('select[name="kind"]').select_option("position")
                admin.locator('select[name="precision"]').select_option("approximate")
                for name,val in dict(label="Датированная точка "+uid,start_year=str(year-5),end_year=str(year+5),latitude="51.05",longitude="39.1").items():
                    admin.locator(f'input[name="{name}"]').fill(val)
                admin.locator('button[value="confirm"]').click()
                admin.get_by_role("button",name="Отозвать подтверждение").wait_for()
                admin.screenshot(path=str(out/f"a08-admin-{width}.png"),full_page=True)
                entry_url=admin.url
                public=ctx.new_page();public.goto(urljoin(origin,map_path),wait_until="networkidle")
                assert public.get_by_text("Наследованная точка "+uid,exact=False).first.is_visible()
                public.locator('input[name="year_from"]').fill(str(year));public.locator('input[name="year_to"]').fill(str(year))
                with public.expect_navigation():public.get_by_role("button",name="Показать период").click()
                public.locator(".historical-map-marker").first.wait_for()
                public.locator("path.leaflet-interactive").first.wait_for()
                assert public.evaluate("L.version")=="1.9.4"
                attribution=public.locator(".leaflet-control-attribution")
                assert attribution.get_by_role("link",name="OpenStreetMap contributors").get_attribute("href")=="https://www.openstreetmap.org/copyright"
                assert attribution.locator('a[href*="leafletjs"],svg').count()==0
                assert public.get_by_text("Наследованная точка "+uid,exact=False).count()==0
                assert public.get_by_text("Историческое название: Старое название "+uid,exact=True).is_visible()
                marker=public.locator(f'.historical-map-marker[title="Датированная точка {uid}"]')
                marker.focus();marker.press("Enter")
                public.locator(".leaflet-popup-content").get_by_text("Датированная точка "+uid,exact=True).wait_for()
                public.wait_for_function("getComputedStyle(document.querySelector('.leaflet-popup')).opacity === '1'")
                if engine.name=="chromium":
                    public.locator(".leaflet-popup-close-button").click()
                    marker.tap()
                    public.locator(".leaflet-popup-content").get_by_text("Датированная точка "+uid,exact=True).wait_for()
                    public.wait_for_function("getComputedStyle(document.querySelector('.leaflet-popup')).opacity === '1'")
                public.screenshot(path=str(out/f"a08-page-{width}.png"),full_page=True)
                public.locator("#historical-map").screenshot(path=str(out/f"a08-map-{width}.png"))
                public.locator('[data-map-kind="place"]').uncheck()
                assert public.locator(f'.historical-map-marker[title="Датированная точка {uid}"]').count()==0
                assert not public.get_by_text("Историческое название: Старое название "+uid,exact=True).is_visible()
                public.locator('[data-map-kind="place"]').check()
                assert public.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                assert admin.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                fallback=nojs.new_page();fallback.goto(public.url,wait_until="domcontentloaded")
                assert fallback.get_by_text("Историческое название: Старое название "+uid,exact=True).is_visible()
                assert fallback.get_by_role("link",name="Источник географии "+uid,exact=False).count()>0
                admin.goto(entry_url,wait_until="domcontentloaded")
                admin.get_by_role("button",name="Отозвать подтверждение").click()
                admin.get_by_text("Закрыто / требует проверки",exact=False).first.wait_for()
                public.reload(wait_until="networkidle")
                assert public.locator(f'.historical-map-marker[title="Датированная точка {uid}"]').count()==0
                assert public.get_by_text("Историческое название: Старое название "+uid,exact=True).is_visible()
                results.append(dict(engine=engine.name,width=width,leaflet="1.9.4",date_filter=True,source=True,ajax=True,
                                    keyboard=True,touch=engine.name=="chromium",fallback=True,withdrawal=True,overflow=False,external_tiles=False))
            finally:ctx.close();nojs.close();browser.close()
    print("A08.1 geography browser:",json.dumps(results,ensure_ascii=False),flush=True)
