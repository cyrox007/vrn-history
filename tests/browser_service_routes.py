"""Actual historical map scan and public ministry places on Chromium/Firefox."""
import json
from urllib.parse import urljoin
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright
from components.models import (Article,ArchivePage,HistoricalEntity,User)
from database import SessionFactory
from test_parish_history import seed
from test_historical_service_routes import save_position,add_event
from browser_geography_observations import offline_leaflet_route

def check_service_routes(app,origin,out):
    results=[]
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];password="synthetic-password";year=1856 if engine.name=="chromium" else 1956
            with SessionFactory() as db:
                admin=User.create_user(db,"route-admin-"+uid,"route-"+uid+"@example.test",password,role="admin")
                article=Article(title="Историческая карта "+uid,slug="route-article-"+uid,status="published",content="<p>Синтетическое свидетельство.</p>",author_id=admin.id)
                db.add(article);db.flush();ids=seed(db,admin,article)
                person=db.get(HistoricalEntity,ids["person"]);person.canonical_name="Настоятель "+uid
                church=db.get(HistoricalEntity,ids["church"]);church.canonical_name="Приход назначения "+uid
                other=db.get(HistoricalEntity,ids["other"]);other.canonical_name="Приход происхождения "+uid
                person_slug,username=person.slug,admin.username
                db.commit()
                save_position(db,ids,ids["church"],start_year=str(year-3),end_year=str(year+3),latitude="51",longitude="39")
                save_position(db,ids,ids["other"],start_year=str(year-3),end_year=str(year+3),latitude="51.3",longitude="39.4")
                add_event(db,ids,"Перевод по документу "+uid,kind="parish_transfer",year=year,related_church_id=ids["other"],related_role="transfer_from")
                add_event(db,ids,"Подтверждённое служение "+uid,kind="parish_service",year=year)
            with app.test_request_context("/"):
                login_path=url_for("auth.login")
                observation_path=url_for("admin.geography_observation",entity_id=ids["church"])
                map_path=url_for("public.historical_map")
                person_path=url_for("public.person_detail",entity_slug=person_slug)
            browser=engine.launch(headless=True)
            ctx=browser.new_context(viewport={"width":width,"height":920},has_touch=engine.name=="chromium")
            ctx.route("**/*",offline_leaflet_route(origin))
            try:
                admin=ctx.new_page();admin.goto(urljoin(origin,login_path),wait_until="domcontentloaded")
                admin.locator('input[name="username_or_email"]').fill(username);admin.locator('input[name="password"]').fill(password)
                with admin.expect_navigation():admin.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                admin.goto(urljoin(origin,observation_path),wait_until="domcontentloaded")
                admin.locator('input[name="q"]').fill("Историческая карта "+uid)
                admin.get_by_role("button",name="Найти ссылку").click()
                admin.get_by_role("link",name="Выбрать: Историческая карта "+uid,exact=False).click()
                exact=admin.get_by_role("link",name="проверить точный оригинал",exact=False)
                exact.wait_for();assert "revision=1" in exact.get_attribute("href")
                admin.locator('select[name="kind"]').select_option("historical_map")
                admin.locator('select[name="precision"]').select_option("unknown")
                admin.locator('input[name="label"]').fill("Карта свидетеля "+uid)
                admin.locator('input[name="start_year"]').fill(str(year));admin.locator('input[name="end_year"]').fill(str(year))
                admin.locator('button[value="confirm"]').click();admin.get_by_role("button",name="Отозвать подтверждение").wait_for()
                admin.screenshot(path=str(out/f"a082-admin-{width}.png"),full_page=True)
                public=ctx.new_page();public.goto(urljoin(origin,map_path)+f"?year_from={year}&year_to={year}",wait_until="domcontentloaded")
                item=public.locator("#historical-observations li").filter(has_text="Карта свидетеля "+uid)
                link=item.get_by_role("link",name="Открыть точный оригинал карты",exact=False);link.wait_for()
                with public.expect_navigation():link.click()
                assert "revision=1" in public.url
                assert "revision=1" in public.locator("figure img").get_attribute("src")
                public.locator("figure img").wait_for()
                assert public.locator("figure img").evaluate("(el)=>el.naturalWidth")>0
                public.goto(urljoin(origin,person_path),wait_until="domcontentloaded")
                with public.expect_navigation():public.get_by_role("link",name="Места служения на карте").click()
                route=public.locator("#historical-service-route")
                route.get_by_text("Из храма:",exact=False).wait_for()
                assert route.get_by_text("Приход происхождения "+uid,exact=True).is_visible()
                assert route.get_by_text("Приход назначения "+uid,exact=True).first.is_visible()
                assert public.locator(".historical-map-marker").count()==3
                assert public.locator("path.leaflet-interactive").count()==0
                attribution=public.locator(".leaflet-control-attribution")
                assert attribution.get_by_role("link",name="OpenStreetMap contributors").get_attribute("href")=="https://www.openstreetmap.org/copyright"
                assert attribution.locator('svg,a[href*="leafletjs"]').count()==0
                public.locator('input[name="year_from"]').fill(str(year));public.locator('input[name="year_to"]').fill(str(year))
                with public.expect_navigation():public.get_by_role("button",name="Показать период").click()
                marker=public.locator(f'.historical-map-marker[title="Перевод по документу {uid}"]').first
                marker.focus();marker.press("Enter")
                public.locator(".leaflet-popup-content").get_by_text("Источники события:",exact=False).wait_for()
                public.wait_for_function("getComputedStyle(document.querySelector('.leaflet-popup')).opacity === '1'")
                public.screenshot(path=str(out/f"a082-page-{width}.png"),full_page=True)
                public.locator("#historical-map").screenshot(path=str(out/f"a082-map-{width}.png"))
                assert public.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                assert admin.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                with SessionFactory() as db:
                    page=db.get(ArchivePage,ids["page"]);page.is_public=False;db.commit()
                public.goto(urljoin(origin,map_path)+f"?year_from={year}&year_to={year}",wait_until="domcontentloaded")
                assert public.locator("#historical-observations li").filter(has_text="Карта свидетеля "+uid).count()==0
                results.append(dict(engine=engine.name,width=width,route=True,exact_scan=True,no_invented_path=True,withdrawal=True,
                                    leaflet_prefix=False,osm_copyright=True,overflow=False))
            finally:ctx.close();browser.close()
    print("A08.2 service routes browser:",json.dumps(results,ensure_ascii=False),flush=True)
