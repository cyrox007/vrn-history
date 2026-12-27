"""Homepage research paths in actual browser; no additional data or script needed."""
from urllib.parse import urljoin

from flask import url_for
from playwright.sync_api import expect, sync_playwright


def check_home_research_start(app, origin, out, *, profiles=None, launch_options=None):
    with app.test_request_context("/"):
        home = url_for("public.home")
        destinations = (
            ("Найти человека", url_for("public.alphabetical")),
            ("Найти храм и приход", url_for("public.historical_map")),
            ("Изучить исторический источник", url_for("public.source_catalog")),
        )
    profiles = profiles or (("chromium", 360), ("chromium", 390), ("firefox", 1440))
    with sync_playwright() as pw:
        for engine, width in profiles:
            browser = getattr(pw, engine).launch(**(launch_options or {}))
            # Static links must function without JavaScript and external services.
            context = browser.new_context(viewport={"width": width, "height": 920},
                                          java_script_enabled=False, has_touch=width < 768)
            context.route("**/*", lambda route: route.continue_()
                          if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page = context.new_page()
                assert page.goto(urljoin(origin, home), wait_until="load").ok
                block = page.get_by_role("region", name="С чего начать исследование")
                expect(block).to_be_visible()
                expect(block.get_by_role("link")).to_have_count(3)
                expect(page.locator("#article-count")).to_be_visible()
                expect(page.locator("#latest-articles-title")).to_be_visible()
                expect(page.locator("#calendar-today-title")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                cards = block.locator("li")
                boxes = [cards.nth(i).bounding_box() for i in range(3)]
                if width < 768:
                    assert boxes[0]["y"] < boxes[1]["y"] < boxes[2]["y"]
                else:
                    assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"]
                    assert max(b["y"] for b in boxes) - min(b["y"] for b in boxes) <= 1
                page.screenshot(path=str(out / f"home-research-{engine}-{width}.png"), full_page=True)
                block.screenshot(path=str(out / f"home-research-block-{engine}-{width}.png"))
                for label, destination in destinations:
                    link = block.get_by_role("link", name=label, exact=True)
                    expect(link).to_have_attribute("href", destination)
                    assert link.bounding_box()["height"] >= 44
                    link.focus()
                    expect(link).to_be_focused()
                    with page.expect_navigation() as navigation:
                        link.press("Enter")
                    assert navigation.value.ok and page.url == urljoin(origin, destination)
                    assert page.goto(urljoin(origin, home), wait_until="load").ok
                print(f"Homepage research start {engine} {width}px: three keyboard links, no JS, no overflow PASS", flush=True)
            finally:
                context.close()
                browser.close()
