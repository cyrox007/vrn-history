"""Approved public header and illustrated intro in real Chromium and Firefox."""
from urllib.parse import urljoin, urlsplit, parse_qs
from flask import url_for
from playwright.sync_api import expect, sync_playwright


def check_approved_home(app, origin, out, *, profiles=None, launch_options=None):
    with app.test_request_context('/'):
        home = url_for('public.home')
        search = url_for('public.search')
        alphabetical = url_for('public.alphabetical')
        mapping = url_for('public.historical_map')
    with sync_playwright() as runtime:
        for engine_name, widths in profiles or (("chromium", (320,390,768)), ("firefox",(1200,1440))):
            engine=getattr(runtime,engine_name)
            browser=engine.launch(**(launch_options or {'headless':True}))
            try:
                for width in widths:
                    mobile=width<=768
                    ctx=browser.new_context(viewport={'width':width,'height':844 if mobile else 900}, reduced_motion='reduce', has_touch=mobile)
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
                    page=ctx.new_page()
                    try:
                        assert page.goto(urljoin(origin, home),wait_until='load').ok
                        page.evaluate('document.fonts.ready')
                        expect(page.get_by_role('heading',name='Именной указатель храмов и персоналий',exact=True)).to_be_visible()
                        expect(page.locator('.hero__subtitle')).to_have_text('По материалам «Воронежских епархиальных ведомостей»')
                        counter=page.locator('#article-count');expect(counter).to_be_visible()
                        count=counter.get_attribute('data-count');assert count.isdecimal()
                        assert ''.join(filter(str.isdecimal,counter.inner_text()))==count
                        assert page.locator('.hero').evaluate("el=>getComputedStyle(el).backgroundImage.includes('home-engraving')")
                        assert page.locator('.header__logo').evaluate('el=>el.complete && el.naturalWidth===192')
                        nav=page.locator('.mobile-nav' if mobile else '.top-nav');expect(nav).to_be_visible()
                        expect(page.locator('.top-nav' if mobile else '.mobile-nav')).to_be_hidden()
                        assert nav.locator('a[aria-current=page]').count()==1
                        expect(nav.locator('a[aria-current=page]')).to_have_text('Главная')
                        assert nav.locator('svg[aria-hidden=true]').count()==(5 if mobile else 8)
                        form=page.locator('#search-form');button=form.get_by_role('button',name='Найти',exact=True)
                        expect(button).to_be_visible()
                        assert form.evaluate("el=>{const b=el.querySelector('button').getBoundingClientRect(),f=el.getBoundingClientRect();return b.left>=f.left&&b.right<=f.right&&b.top>=f.top&&b.bottom<=f.bottom&&parseFloat(getComputedStyle(el).borderTopLeftRadius)>=20}")
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                        if mobile:
                            assert nav.locator('a').all_text_contents()==['Главная','Статьи','Указатель','Карта']
                            expect(nav.get_by_role('link',name='Указатель',exact=True)).to_have_attribute('href',alphabetical)
                            expect(nav.get_by_role('link',name='Карта',exact=True)).to_have_attribute('href',mapping)
                            assert nav.locator('a,button').evaluate_all('els=>els.every(el=>el.getBoundingClientRect().height>=44)')
                            assert nav.evaluate('el=>Math.abs(el.getBoundingClientRect().bottom-innerHeight)<=1')
                            expect(page.locator('#desktop-menu-btn')).to_be_visible()
                            assert page.locator('#desktop-menu-btn').bounding_box()['height']>=44
                        else:
                            assert nav.locator('.top-nav--item').count()==8
                            expect(page.locator('#desktop-menu-btn')).to_be_visible()
                            assert nav.evaluate('el=>{const y=[...el.querySelectorAll(".top-nav--item")].map(n=>n.getBoundingClientRect().top);return Math.max(...y)-Math.min(...y)<=2}')
                        for social in page.locator('.sub_header__social a').all():
                            expect(social).to_be_visible()
                            assert social.bounding_box()['height']>=44
                        if width in (320,390,1440):
                            page.screenshot(path=str(out/f'approved-home-{engine.name}-{width}.png'),animations='disabled')
                        opener=page.locator('#burger_btn' if mobile else '#desktop-menu-btn');opener.click()
                        drawer=page.locator('#floating-categories');sheet=page.locator('#mobile-sections')
                        if mobile:
                            expect(sheet).to_have_attribute('aria-hidden','false')
                            expect(page.locator('#close-sections')).to_be_focused()
                            expect(drawer).to_have_attribute('aria-hidden','true')
                            assert sheet.locator('.category-tree').count()==0
                            assert sheet.evaluate('el=>Math.abs(el.getBoundingClientRect().bottom-innerHeight)<=1 && el.getBoundingClientRect().height<innerHeight*0.6')
                            assert sheet.locator('.sections-links a').count()==3
                            for name in ('Источники','Словарь','Календарь'):
                                expect(sheet.get_by_role('link',name=name,exact=True)).to_be_visible()
                            if width==390: page.screenshot(path=str(out/'approved-home-mobile-more.png'),animations='disabled')
                            sheet.get_by_role('button',name='Категории',exact=True).click()
                            expect(sheet).to_have_attribute('aria-hidden','true')
                            expect(drawer).to_have_attribute('aria-hidden','false')
                            expect(page.locator('#close-categories')).to_be_focused()
                            expect(drawer.locator('.category-tree')).to_be_visible()
                            assert drawer.locator('.sections-links').count()==0
                            assert page.get_by_role('dialog').count()==1
                            if width==390: page.screenshot(path=str(out/'approved-home-mobile-categories.png'),animations='disabled')
                            page.keyboard.press('Escape');expect(opener).to_be_focused()
                            # Direct catalog trigger, independent of the sheet.
                            direct=page.locator('#desktop-menu-btn');direct.click()
                            expect(drawer).to_have_attribute('aria-hidden','false')
                            expect(sheet).to_have_attribute('aria-hidden','true')
                            page.keyboard.press('Escape');expect(direct).to_be_focused()
                        else:
                            expect(drawer).to_have_attribute('aria-hidden','false')
                            expect(page.locator('#close-categories')).to_be_focused()
                            expect(drawer.locator('.category-tree')).to_be_visible()
                            page.keyboard.press('Escape');expect(opener).to_be_focused()
                        expect(drawer).to_have_attribute('aria-hidden','true')
                        expect(sheet).to_have_attribute('aria-hidden','true')
                        if mobile:
                            nav.get_by_role('link',name='Статьи',exact=True).click()
                            page.wait_for_function("location.hash === '#latest-articles-title'")
                            expect(nav.get_by_role('link',name='Статьи',exact=True)).to_have_attribute('aria-current','location')
                            assert page.locator('#latest-articles-title').evaluate("el=>el.getBoundingClientRect().top>=document.querySelector('.sub_header').getBoundingClientRect().bottom-1")
                            page.evaluate('window.scrollTo(0,document.documentElement.scrollHeight)')
                            page.wait_for_function('scrollY+innerHeight>=document.documentElement.scrollHeight-2')
                            assert page.locator('footer').evaluate("el=>el.getBoundingClientRect().bottom<=document.querySelector('.mobile-nav').getBoundingClientRect().top+1")
                            page.goto(origin+home,wait_until='load')
                        form.locator('#search-input').fill('Иван')
                        with page.expect_navigation() as nav_result: button.click()
                        assert nav_result.value.ok
                        actual=urlsplit(page.url);assert actual.path==search and parse_qs(actual.query).get('q')==['Иван']
                        print(f'Approved homepage {engine.name} {width}px: actual header, art, bottom nav, drawer, search and no overflow PASS',flush=True)
                    finally:ctx.close()
                if engine.name=='chromium':
                    ctx=browser.new_context(viewport={'width':390,'height':844},java_script_enabled=False)
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
                    try:
                        page=ctx.new_page();assert page.goto(origin+home,wait_until='load').ok
                        form=page.locator('#search-form');form.locator('#search-input').fill('Иван')
                        with page.expect_navigation() as nav_result:form.get_by_role('button',name='Найти',exact=True).click()
                        assert nav_result.value.ok and parse_qs(urlsplit(page.url).query).get('q')==['Иван']
                        print('Approved homepage native GET form without JavaScript PASS',flush=True)
                    finally:ctx.close()
            finally:browser.close()
