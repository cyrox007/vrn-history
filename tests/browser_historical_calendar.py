"""A09 real public page at desktop and mobile widths."""
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright
from flask import url_for
from database import SessionFactory
from test_historical_calendar_postgres import calendar_fixture


def check_historical_calendar(app,origin,out):
    with SessionFactory() as db:
        suffix,article,entity,citation_article,claim=calendar_fixture(db)
        claim("ordination",1900,1,1)
        claim("consecration",1900,1,None)
        claim("appointment",1900,1,13,style=None)
        db.commit()
    with app.test_request_context("/"):
        route=url_for("public.calendar")
    with sync_playwright() as runtime:
        for engine,width in ((runtime.chromium,390),(runtime.firefox,1440)):
            browser=engine.launch(headless=True)
            ctx=browser.new_context(viewport={"width":width,"height":900})
            ctx.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
            try:
                page=ctx.new_page()
                page.goto(origin+"/",wait_until="domcontentloaded")
                if width==390:
                    page.get_by_role("button",name="Открыть категории").click()
                    page.locator("#floating-categories").get_by_role("link",name="Исторический и церковный календарь").click()
                else:
                    nav=page.locator(".top-nav")
                    assert nav.locator(".top-nav--item").evaluate_all("items => new Set(items.map(x => Math.round(x.getBoundingClientRect().top))).size === 1")
                    nav.get_by_role("link",name="Календарь",exact=True).click()
                page.get_by_role("heading",name="Исторический и церковный календарь").wait_for()
                page.locator('input[name="date"]').fill("2026-01-13")
                with page.expect_navigation():
                    page.get_by_role("button",name="Показать дату").click()
                page.get_by_role("heading",name="Исторический и церковный календарь").wait_for()
                page.get_by_text("1900-01-01 (ст. ст.) / 1900-01-13 (н. ст.)",exact=False).wait_for()
                page.get_by_text("Документальные даты без установленного календарного стиля",exact=True).wait_for()
                assert page.get_by_text("126 лет",exact=True).is_visible()
                assert "ЗАКРЫТЫЙ ТЕКСТ" not in page.content()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.screenshot(path=str(out/f"a09-calendar-{width}.png"),full_page=True)
                page.locator('input[name="date"]').fill("2025-12-31")
                page.locator('select[name="style"]').select_option("julian")
                with page.expect_navigation():
                    page.get_by_role("button",name="Показать дату").click()
                assert page.get_by_text("2026-01-13 — новый стиль",exact=True).is_visible()
                page.get_by_role("link",name="Следующий день →").click()
                assert page.get_by_text("2026-01-14 — новый стиль",exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            finally:
                ctx.close();browser.close()
    print("A09 calendar browser: Chromium390/Firefox1440 PASS",flush=True)
