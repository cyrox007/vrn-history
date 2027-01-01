"""R02: real hit-testing and touch navigation around the approved sticky bars."""
from urllib.parse import urljoin

from flask import url_for
from playwright.sync_api import expect, sync_playwright


def tap_visible(page, link):
    """Use raw viewport coordinates, not Playwright's automatic scrolling."""
    point = link.evaluate("""el => {
        const r = el.getClientRects()[0];
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        return {x, y, hit: el.contains(document.elementFromPoint(x, y))};
    }""")
    assert point['hit'], point
    page.touchscreen.tap(point['x'], point['y'])


def touch_scroll(page, element):
    """A genuine Chromium touch gesture inside an overflowing popup."""
    box = element.bounding_box()
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] - 12
    step = min(12, (box['height'] - 24) / 6)
    session = page.context.new_cdp_session(page)
    try:
        session.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
        for i in range(1, 7):
            session.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x, 'y': y - i*step}]})
        session.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        expect(element).to_be_visible()
        page.wait_for_function('el=>el.scrollTop>0', arg=element.element_handle())
    finally:
        session.detach()


def check_sticky_surfaces(app, origin, hot, out, *, article_path=None, profiles=None, launch_options=None):
    with app.test_request_context('/'):
        alphabet_path = url_for('public.alphabetical')
        source_path = url_for('public.source_detail', source_id=hot)
        article_path = article_path or url_for('public.article_detail', article_slug='source-ci-article-127')
    profiles = profiles or (('chromium', (320, 390, 700, 768)), ('firefox', (1440,)))
    with sync_playwright() as runtime:
        for engine, widths in profiles:
            browser = getattr(runtime, engine).launch(**(launch_options or {'headless': True}))
            try:
                for width in widths:
                    mobile = width <= 768
                    context = browser.new_context(viewport={'width': width, 'height': 844}, has_touch=mobile, reduced_motion='reduce')
                    context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/') else route.abort())
                    try:
                        page = context.new_page()
                        if mobile:
                            for name, target in (('К примечанию', article_path + '#footnote-1'), ('Карточка источника', source_path)):
                                assert page.goto(urljoin(origin, article_path), wait_until='load').ok
                                marker = page.locator('#footnote-ref-1-1')
                                marker.scroll_into_view_if_needed(); marker.tap()
                                preview = page.locator('.article-footnote-preview').first
                                expect(preview).to_be_visible()
                                assert preview.evaluate("""el => {
                                    const r = el.getBoundingClientRect(), bar = document.querySelector('.mobile-nav').getBoundingClientRect();
                                    return r.top >= 0 && r.bottom <= bar.top && r.left >= 0 && r.right <= innerWidth;
                                }""")
                                link = preview.get_by_role('link', name=name, exact=True)
                                if width == 390 and name == 'К примечанию':
                                    # Synthetic long citation in the actual preview; ensure
                                    # it remains scrollable without covering the fixed bars.
                                    preview.locator('span').first.evaluate("el=>el.textContent+=' Длинная синтетическая цитата.'.repeat(120)")
                                    assert preview.evaluate('el=>el.scrollHeight>el.clientHeight')
                                    touch_scroll(page, preview)
                                    preview.evaluate('el=>el.scrollTop=el.scrollHeight')
                                if name == 'К примечанию':
                                    page.screenshot(path=str(out / f'r02-footnote-{width}.png'))
                                tap_visible(page, link)
                                page.wait_for_url(urljoin(origin, target))
                                if name == 'К примечанию':
                                    # Confirm the reference destination and real source link, not an unrelated navigation.
                                    source = page.locator('#footnote-1').get_by_role('link', name='Карточка источника', exact=True)
                                    source.scroll_into_view_if_needed(); tap_visible(page, source)
                                    page.wait_for_url(urljoin(origin, source_path))
                        else:
                            assert page.goto(urljoin(origin, article_path), wait_until='load').ok
                            marker = page.locator('#footnote-ref-1-1'); marker.focus()
                            preview = page.locator('.article-footnote-preview').first
                            expect(preview).to_be_visible()
                            assert preview.evaluate("el=>getComputedStyle(el).position==='absolute'")
                            page.keyboard.press('Escape'); expect(marker).to_be_focused(); expect(preview).to_be_hidden()

                        assert page.goto(urljoin(origin, alphabet_path), wait_until='load').ok
                        page.evaluate('document.fonts.ready')
                        nav = page.locator('.alphabet-nav-wrap')
                        nav.evaluate("el=>window.scrollTo(0,el.getBoundingClientRect().top+scrollY+180)")
                        # Select an existing populated section, not one of the empty letter anchors.
                        letter = nav.locator('a[data-letter-link]').filter(has=page.locator('small')).all()
                        link = next(item for item in letter if int(item.locator('small').inner_text()) > 0)
                        link.evaluate("el=>{const scroller=el.closest('.alphabet-nav');scroller.scrollLeft+=el.getBoundingClientRect().left-scroller.getBoundingClientRect().left;}")
                        page.wait_for_function("""() => {
                            const nav = document.querySelector('.alphabet-nav-wrap').getBoundingClientRect();
                            const search = document.querySelector('.sub_header').getBoundingClientRect();
                            return Math.abs(nav.top-search.bottom)<1;
                        }""")
                        # A real height change after page load must move the sticky
                        # alphabet with the search (e.g. zoom/font/layout changes).
                        search = page.locator('.sub_header')
                        search.evaluate("el=>el.style.paddingBlock='24px'")
                        page.wait_for_function("""() => Math.abs(document.querySelector('.alphabet-nav-wrap').getBoundingClientRect().top-document.querySelector('.sub_header').getBoundingClientRect().bottom)<1""")
                        search.evaluate("el=>el.style.removeProperty('padding-block')")
                        page.wait_for_function("""() => Math.abs(document.querySelector('.alphabet-nav-wrap').getBoundingClientRect().top-document.querySelector('.sub_header').getBoundingClientRect().bottom)<1""")
                        # Even the formerly covered top pixels must receive the letter's hit.
                        assert link.evaluate("""el => {
                            const r = el.getBoundingClientRect(), b = el.closest('.alphabet-nav').getBoundingClientRect();
                            const x = (Math.max(r.left,b.left)+Math.min(r.right,b.right))/2;
                            return [r.top+2,r.top+r.height/2,r.bottom-2].every(y=>el.contains(document.elementFromPoint(x,y)));
                        }""")
                        target = link.get_attribute('href')
                        page.screenshot(path=str(out / f'r02-alphabet-{engine}-{width}.png'))
                        if mobile: tap_visible(page, link)
                        else: link.click()
                        page.wait_for_function("hash=>decodeURIComponent(location.hash)===decodeURIComponent(hash)", arg=target)
                        assert page.url.split('#')[0] == urljoin(origin, alphabet_path)
                        heading = page.locator(target).locator('h2')
                        expect(heading).to_be_visible()
                        assert heading.evaluate("el=>el.getBoundingClientRect().top>=document.querySelector('.alphabet-nav-wrap').getBoundingClientRect().bottom-1")
                        print(f'R02 sticky surfaces {engine} {width}px: footnote, source, full letter hit and anchor PASS', flush=True)
                    finally:
                        context.close()
                    if width in (390,1440):
                        no_js = browser.new_context(viewport={'width': width, 'height': 844}, java_script_enabled=False, reduced_motion='reduce')
                        no_js.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/') else route.abort())
                        try:
                            page = no_js.new_page()
                            assert page.goto(urljoin(origin, alphabet_path), wait_until='load').ok
                            page.locator('.alphabet-nav-wrap').evaluate('el=>window.scrollTo(0,el.getBoundingClientRect().top+scrollY+180)')
                            assert page.locator('.alphabet-nav-wrap').evaluate("el=>el.getBoundingClientRect().top>=document.querySelector('.sub_header').getBoundingClientRect().bottom-1")
                            print(f'R02 sticky alphabet no-JS {engine} {width}px PASS',flush=True)
                        finally:
                            no_js.close()
            finally:
                browser.close()
