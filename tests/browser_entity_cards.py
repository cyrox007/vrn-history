"""A14 actual browser: card navigation, two selections, live genealogy, focused map."""
import os
from playwright.sync_api import sync_playwright
from database import SessionFactory
from components.models import ArticleCitation, Article, ArticleProfile, HistoricalEntity, User
from browser_geography_observations import offline_leaflet_route
from test_a14_postgres import seed_card
from test_parish_history import seed
from test_historical_service_routes import save_position

def check_entity_cards(app,origin,out):
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            with SessionFactory() as db:
                ids,suffix=seed_card(db)
                admin=User.create_user(db,"a14-admin-"+suffix,"a14-admin-"+suffix+"@example.test","synthetic-password",role="admin")
                article=Article(title="Приход "+suffix,slug="a14-parish-"+suffix,status="published",content="<p>Фикстура</p>",author=admin)
                db.add(article);db.flush()
                parish=seed(db,admin,article);db.commit()
                save_position(db,parish,parish["church"],label="Документальная точка "+suffix)
                place_article=Article(title="Место "+suffix,slug="a14-place-material-"+suffix,status="published",content="<p>Фикстура</p>",author=admin)
                place=HistoricalEntity(kind="place",canonical_name="Место "+suffix,slug="a14-place-"+suffix,primary_article=place_article)
                place_article.profile=ArticleProfile(kind="article",entity=place)
                db.add(place);db.commit()
                place_slug=place.slug
                save_position(db,parish,place.id,label="Документальное место "+suffix)

            browser=engine.launch()
            ctx=browser.new_context(viewport={"width":width,"height":900})
            actual_map=bool(os.getenv("A08_LEAFLET_FIXTURE"))
            ctx.route("**/*",offline_leaflet_route(origin) if actual_map else
                (lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort()))
            try:
                page=ctx.new_page()
                page.goto(origin+"/people/"+ids["root_slug"],wait_until="domcontentloaded")
                nav=page.locator(".entity-card__nav a[href='#entity-timeline-heading']")
                nav.focus();nav.press("Enter")
                page.locator('[name="year_from"]').fill("1889");page.locator('[name="year_to"]').fill("1891")
                page.locator('[name="compare_from"]').fill("1919");page.locator('[name="compare_to"]').fill("1921")
                page.get_by_role("button",name="Показать хронологию").click()
                selections=page.locator(".entity-selection")
                assert selections.count()==2
                assert selections.nth(0).locator("h4").filter(has_text="Ранняя дата "+suffix).count()==1
                assert selections.nth(0).locator("blockquote").filter(has_text="Прямая цитата Ранняя дата "+suffix).count()==1
                assert selections.nth(1).locator("h4").filter(has_text="Поздняя дата "+suffix).count()==1
                assert page.locator(".genealogy__chart svg .genealogy__line").count()==1
                assert page.get_by_text("Одна и та же запись в обеих выборках: 1.",exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                # A fresh visit to the same selection (without its fragment)
                # captures the genuine top of the page, not a sticky header mid-scroll.
                evidence_page=ctx.new_page()
                try:
                    evidence_page.goto(page.url.split("#",1)[0],wait_until="load")
                    assert evidence_page.locator(".entity-selection").count()==2
                    evidence_page.screenshot(path=str(out/f"a14-person-{width}.png"),full_page=True)
                finally:
                    evidence_page.close()
                with SessionFactory() as db:
                    db.delete(db.get(ArticleCitation,ids["citation"]));db.commit()
                page.reload(wait_until="domcontentloaded")
                assert page.locator(".genealogy__chart svg .genealogy__line").count()==0
                page.goto(origin+"/churches/"+parish["slug"],wait_until="domcontentloaded")
                assert page.get_by_text("Документальная точка "+suffix,exact=False).count()==1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=str(out/f"a14-church-{width}.png"),full_page=True)
                page.get_by_role("link",name="Географические свидетельства на карте").click()
                assert "entity=" in page.url
                page.locator("#historical-observations li").filter(has_text="Документальная точка "+suffix).wait_for(state="visible")
                assert not page.get_by_text("Документальное место "+suffix,exact=False).count()
                if actual_map:
                    page.locator(".historical-map-marker").first.wait_for()
                    assert page.locator(".historical-map-marker").count()==1
                    attribution=page.locator(".leaflet-control-attribution")
                    assert attribution.get_by_role("link",name="OpenStreetMap contributors").get_attribute("href")=="https://www.openstreetmap.org/copyright"
                    assert not attribution.locator('svg,a[href*="leafletjs"]').count()
                    page.locator("#historical-map").screenshot(path=str(out/f"a14-map-{width}.png"))
                church_map=page.url
                page.goto(origin+"/places/"+place_slug,wait_until="domcontentloaded")
                assert page.get_by_text("Документальное место "+suffix,exact=False).count()==1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=str(out/f"a14-place-{width}.png"),full_page=True)
                page.get_by_role("link",name="Географические свидетельства на карте").click()
                assert "entity="+place_slug in page.url
                page.locator("#historical-observations li").filter(has_text="Документальное место "+suffix).wait_for(state="visible")
                assert not page.get_by_text("Документальная точка "+suffix,exact=False).count()
                page.goto(church_map,wait_until="domcontentloaded")
                with SessionFactory() as db:
                    db.get(ArticleCitation,parish["citation"]).pages="99";db.commit()
                page.reload(wait_until="domcontentloaded")
                assert page.get_by_text("Документальная точка "+suffix,exact=False).count()==0
            finally:browser.close()
    print("A14 entity cards Chromium390/Firefox1440 PASS; comparison, graph/source revocation, focused church/place map; pinned Leaflet="+str(bool(os.getenv("A08_LEAFLET_FIXTURE"))))
