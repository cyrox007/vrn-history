"""Chromium/Firefox smoke and screenshots for real public Flask routes."""
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright
from sqlalchemy import select
from werkzeug.serving import make_server

from components.models import ArticleCitation
from services.research_data import sync_article_research
from test_article_footnotes import citation, marker
from test_public_routes_runtime import PublicRouteRuntimeTests
from test_research_sources import payload


def main():
    PublicRouteRuntimeTests.setUpClass()
    fixture = PublicRouteRuntimeTests()
    fixture.setUp()
    server = None
    try:
        row = citation(pages="314", archive_code="ГАВО Ф. 1")
        fixture.article.content = "<p>Документ " + marker(row) + "</p>"
        sync_article_research(fixture.db, fixture.article, payload(row))
        fixture.db.commit()
        source_id = fixture.db.scalar(select(ArticleCitation.source_id).where(
            ArticleCitation.article_id == fixture.article.id))
        article_path = fixture._url("public.article_detail_with_category",
                                    category_slug=fixture.category.slug, article_slug=fixture.article.slug)
        server = make_server("127.0.0.1", 0, fixture.app)
        origin = f"http://127.0.0.1:{server.server_port}"
        fixture.app.config["PUBLIC_BASE_URL"] = origin
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        folder = Path("artifacts/source-directory")
        folder.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as runtime:
            for name in ("chromium", "firefox"):
                browser = getattr(runtime, name).launch(headless=True)
                for width in (320, 390, 1440):
                    page = browser.new_page(viewport={"width": width, "height": 900}, java_script_enabled=False)
                    assert page.goto(origin + "/sources/").status == 200
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    filters = page.get_by_role("search", name="Поиск источников")
                    filters.get_by_role("searchbox", name="Поиск", exact=True).fill("ГАВО")
                    filters.get_by_role("button", name="Найти", exact=True).click()
                    source = page.locator(f".source-results a[href='/sources/{source_id}/']")
                    assert source.count() == 1
                    page.screenshot(path=folder / f"{name}-{width}-catalog.png", full_page=True)
                    source.click()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    assert page.locator("h2#publications-heading").is_visible()
                    page.screenshot(path=folder / f"{name}-{width}-detail.png", full_page=True)
                    page.locator(f"a[href='{article_path}#footnote-1']").click()
                    assert page.url.endswith("#footnote-1")
                    page.locator("#footnote-1").get_by_role("link", name="Карточка источника").click()
                    assert page.url.endswith(f"/sources/{source_id}/")
                    print(f"{name} {width}px: catalog, search, overflow, source, citation, source PASS", flush=True)
                    page.close()
                browser.close()
    finally:
        if server:
            server.shutdown()
            server.server_close()
        fixture.tearDown()


if __name__ == "__main__":
    main()
