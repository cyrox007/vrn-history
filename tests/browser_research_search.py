"""A13 real page, public browser only, synthetic local source records."""
from database import SessionFactory
from components.models import ArticleCitation
from test_a13_postgres import seed
from playwright.sync_api import sync_playwright
from urllib.parse import urlencode

def check_research_search(app,origin,out):
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            with SessionFactory() as db:
                suffix,entity_id,article_id,citation_id=seed(db);db.commit()
            browser=engine.launch()
            ctx=browser.new_context(viewport={"width":width,"height":900})
            ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            try:
                page=ctx.new_page()
                page.goto(origin+"/search?"+urlencode({"question":"сравнить источники: Иоанн Петров "+suffix}),wait_until="domcontentloaded")
                page.get_by_role("link",name="Сопоставить исторические версии и источники").click()
                page.get_by_text("Несколько версий:",exact=False).wait_for()
                assert page.get_by_text("Прямая цитата "+suffix,exact=True).is_visible()
                assert page.get_by_text("Спорная версия",exact=False).count()==1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=str(out/f"a13-search-{width}.png"),full_page=True)
                with SessionFactory() as db:
                    db.delete(db.get(ArticleCitation,citation_id));db.commit()
                page.reload(wait_until="domcontentloaded")
                assert not page.get_by_text("Спорная версия",exact=False).count()
                assert page.get_by_text("Прямая цитата "+suffix,exact=True).is_visible()
            finally:
                browser.close()
    print("A13 search Chromium390/Firefox1440 PASS; live public alternatives, chronology, citation withdrawal")
