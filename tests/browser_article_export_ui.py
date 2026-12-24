"""Публичные компактные действия: нативные загрузки, буфер и раскрытие."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


ARTICLE_PATH = "/article/source-ci-article-126"


def _overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.url


def _tooltip(page, locator):
    expect(locator).to_be_focused()
    page.wait_for_function("element => getComputedStyle(element, '::after').visibility === 'visible' && "
                           "getComputedStyle(element, '::after').opacity === '1'", arg=locator.element_handle())
    _overflow(page)


def _observed_click(page, summary):
    # Проверяем анимацию синхронно после штатного обработчика, а не случайным sleep.
    summary.evaluate("""node => node.addEventListener('click', () => {
      const pane = node.parentElement;
      window.exportAnimation = {open: pane.open, running: pane.getAnimations().some(a => a.playState === 'running')};
    }, {once: true})""")
    summary.focus()
    page.keyboard.press("Enter")
    return page.evaluate("window.exportAnimation")


def _capture(page, out, width, state):
    quote = page.locator("[data-article-citation]")
    pane = page.locator("#scientific-export")
    quote.evaluate("node => node.scrollIntoView({block: 'center', behavior: 'instant'})")
    page.evaluate("document.activeElement?.blur()")
    page.mouse.move(0, 0)
    page.wait_for_timeout(200)
    page.locator("[data-article-citation]").screenshot(path=out / f"article-citation-{width}.png")
    pane.screenshot(path=out / f"article-export-{state}-{width}.png")


def check_article_export_ui(origin, out, cases, profiles=(("chromium", 390), ("firefox", 1440))):
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for engine, width in profiles:
            browser = getattr(pw, engine).launch(headless=True)
            context = browser.new_context(viewport={"width": width, "height": 900}, accept_downloads=True)
            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
            if engine == "chromium":
                context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
            page = context.new_page()
            try:
                assert page.goto(origin + ARTICLE_PATH, wait_until="networkidle").ok
                quote = page.locator("[data-article-citation]")
                description = page.locator("#article-citation-text")
                copy = page.get_by_role("button", name="Скопировать ссылку для цитирования", exact=True)
                pane = page.locator("#scientific-export")
                summary = pane.locator("summary")
                links = pane.locator("a")
                expect(copy).to_be_visible()
                cb, qb = copy.bounding_box(), quote.bounding_box()
                assert cb["width"] >= 44 and cb["height"] >= 44 and cb["x"] > qb["x"] + qb["width"] / 2
                assert cb["y"] < description.bounding_box()["y"]
                expect(links).to_have_count(6)
                expect(links.first).not_to_be_visible()
                _overflow(page)
                _capture(page, out, width, "collapsed")

                copy.hover()
                page.wait_for_function("element => getComputedStyle(element, '::after').opacity === '1'", arg=copy.element_handle())
                _overflow(page)
                copy.focus()
                page.keyboard.press("Tab")
                page.keyboard.press("Shift+Tab")
                _tooltip(page, copy)
                page.keyboard.press("Enter")
                status = page.locator("[data-citation-status]")
                expect(status).not_to_have_text("")
                if "выделена" in status.inner_text():
                    page.keyboard.press("Control+c")
                page.evaluate("""()=>{const sink=document.createElement('textarea');sink.id='ci-export-paste';
                    document.body.append(sink);window.ciExportPaste=null;
                    sink.addEventListener('paste',event=>{window.ciExportPaste=event.clipboardData.getData('text/plain');event.preventDefault();});sink.focus();}""")
                page.keyboard.press("Control+v")
                page.wait_for_function("window.ciExportPaste !== null")
                assert page.evaluate("window.ciExportPaste") == description.inner_text().strip()
                page.evaluate("document.getElementById('ci-export-paste').remove()")

                assert _observed_click(page, summary) == {"open": True, "running": True}
                page.wait_for_function("document.querySelector('#scientific-export').open && "
                                       "!document.querySelector('#scientific-export').classList.contains('is-animating')")
                boxes = [link.bounding_box() for link in links.all()]
                assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 1
                assert all(box["width"] >= 44 and box["height"] >= 44 for box in boxes), boxes
                group_boxes = [group.bounding_box() for group in pane.locator(".article-export__group").all()]
                gaps = [right["x"] - left["x"] - left["width"] for left, right in zip(group_boxes, group_boxes[1:])]
                assert min(gaps) >= 12 and abs(gaps[0] - gaps[1]) < 1, gaps
                row = pane.locator(".article-export__actions")
                separators = row.evaluate("""node => {
                  const before = getComputedStyle(node, '::before'), after = getComputedStyle(node, '::after');
                  return {before: before.display, after: after.display,
                          left: parseFloat(before.left), right: parseFloat(after.right)};
                }""")
                if width == 390:
                    assert separators["before"] == separators["after"] == "none", separators
                else:
                    row_box = row.bounding_box()
                    lines = [row_box["x"] + separators["left"], row_box["x"] + row_box["width"] - separators["right"] - 1]
                    for line, left, right in zip(lines, group_boxes, group_boxes[1:]):
                        assert line - left["x"] - left["width"] >= 7 and right["x"] - line - 1 >= 7, (line, left, right)
                _overflow(page)
                _capture(page, out, width, "expanded")
                summary.focus()
                for label, ext, _mime, signature, _sample in cases:
                    link = pane.get_by_role("link", name=label, exact=True)
                    page.keyboard.press("Tab")
                    _tooltip(page, link)
                    assert link.get_attribute("data-tooltip") == label
                    with page.expect_download() as trigger:
                        page.keyboard.press("Enter")
                    download = trigger.value
                    assert download.failure() is None
                    assert download.suggested_filename.startswith("Приёмка-")
                    assert download.suggested_filename.endswith("." + ext)
                    assert Path(download.path()).read_bytes().startswith(signature)
                assert _observed_click(page, summary) == {"open": True, "running": True}
                page.wait_for_function("!document.querySelector('#scientific-export').open")
                expect(links.first).not_to_be_visible()
                # Повторное нажатие в середине анимации должно вернуть закрытое состояние.
                pane.evaluate("""node => {const summary=node.querySelector('summary');summary.click();summary.click();}""")
                page.wait_for_function("!document.querySelector('#scientific-export').open && "
                                       "!document.querySelector('#scientific-export').classList.contains('is-animating')")
                page.emulate_media(reduced_motion="reduce")
                # Native click: the state change may occur after the click event listener.
                observed = _observed_click(page, summary)
                assert not observed["running"] and pane.evaluate("node => node.open")
                expect(links.first).to_be_visible()
                observed = _observed_click(page, summary)
                assert not observed["running"] and not pane.evaluate("node => node.open")

                no_js = browser.new_context(viewport={"width": width, "height": 900}, java_script_enabled=False)
                try:
                    native = no_js.new_page()
                    native.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                    assert native.goto(origin + ARTICLE_PATH).ok
                    assert native.locator("[data-citation-copy]").get_attribute("hidden") is not None
                    native_summary = native.locator("#scientific-export summary")
                    native_summary.focus()
                    native.keyboard.press("Enter")
                    assert native.locator("#scientific-export").get_attribute("open") is not None
                    expect(native.locator("#scientific-export a")).to_have_count(6)
                    expect(native.locator("#scientific-export a").first).to_be_visible()
                    _overflow(native)
                    native.keyboard.press("Enter")
                    assert native.locator("#scientific-export").get_attribute("open") is None
                finally:
                    no_js.close()
                print(f"article-export-ui {engine} {width}px: copy, tooltips, six downloads in one row, "
                      "open/close animation, reduced-motion, no JS PASS", flush=True)
            finally:
                context.close()
                browser.close()
