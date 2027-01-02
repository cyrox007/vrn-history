"""Actual A07 admin/public browser acceptance with synthetic publications."""
import json
from urllib.parse import urljoin
from uuid import uuid4
from xml.etree import ElementTree
from flask import url_for
from playwright.sync_api import sync_playwright
from components.models import Article,ArticleCitation,ResearchSource,User,DictionaryEntry,DictionaryLink
from database import SessionFactory
from services.dictionary import save_entry,citation_token
from browser_admin_fields import assert_admin_fields
from browser_admin_settings_style import assert_settings_ui
from browser_sticky_surfaces import touch_scroll


def check_dictionary(app,origin,out):
    results=[]
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];password='synthetic-password'
            original='<p>Синтетический термин и <a href="/existing">термин</a>.</p><p>Другая строка.</p>'
            with SessionFactory() as db:
                admin=User.create_user(db,'dictionary-admin-'+uid,'dict-admin-'+uid+'@example.test',password,role='admin')
                editor=User.create_user(db,'dictionary-editor-'+uid,'dict-editor-'+uid+'@example.test',password,role='editor')
                article=Article(title='Словарная публикация '+uid,slug='dictionary-article-'+uid,content=original,status='published',author_id=editor.id)
                evidence=Article(title='Словарное основание '+uid,slug='dictionary-evidence-'+uid,content='<p>Синтетическое свидетельство</p>',status='published',author_id=admin.id)
                source=ResearchSource(title='Синтетический источник '+uid,source_type='archive',fingerprint=uuid4().hex)
                citation=ArticleCitation(source=source,article=evidence,pages='21')
                db.add_all([article,citation]);db.commit()
                article_id,citation_id,admin_id,slug=article.id,citation.id,admin.id,article.slug
                admin_login,editor_login=admin.username,editor.username
            with app.test_request_context('/'):
                login_url=url_for('auth.login');new_url=url_for('admin.dictionary_entry');admin_catalog=url_for('admin.dictionary_catalog')
                article_admin=url_for('admin.article_dictionary',article_id=article_id)
                editor_url=url_for('admin.articles_edit',article_id=article_id)
                public_url=url_for('public.article_detail',article_slug=slug)
                catalog_url=url_for('public.dictionary_catalog');sitemap_url=url_for('public.sitemap')
            browser=engine.launch(headless=True)
            ctx=browser.new_context(viewport={'width':width,'height':900})
            editor_ctx=browser.new_context(viewport={'width':width,'height':900})
            anon=browser.new_context(viewport={'width':width,'height':900},has_touch=engine.name=='chromium')
            for context in (ctx,editor_ctx,anon):
                context.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
            def login(context,username):
                tab=context.new_page();tab.goto(urljoin(origin,login_url),wait_until='domcontentloaded')
                tab.locator('input[name="username_or_email"]').fill(username);tab.locator('input[name="password"]').fill(password)
                with tab.expect_navigation():tab.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                return tab
            def sitemap_links():
                response=anon.request.get(urljoin(origin,sitemap_url))
                assert response.status==200
                urls=[node.text for node in ElementTree.fromstring(response.body()).findall(".//{*}loc")]
                assert len(urls)==len(set(urls))
                return set(urls)
            try:
                public=anon.new_page();public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                assert public.locator('.article-dictionary-link').count()==0
                before=public.locator('[data-article-copy-body]').inner_text()
                admin=login(ctx,admin_login);admin.goto(urljoin(origin,admin_catalog)+'?q='+uid,wait_until='domcontentloaded')
                assert_settings_ui(admin,expect_lists=True,expect_header_action=True)
                admin.screenshot(path=str(out/f'dictionary-empty-{width}.png'),full_page=True)
                admin.get_by_role('link',name='Добавить карточку').click()
                admin.locator('input[name="q"]').fill(uid)
                admin.get_by_role('button',name='Найти ссылку').click()
                admin.get_by_role('link',name='Выбрать: Словарное основание '+uid+' · Синтетический источник '+uid+' · 21').click()
                admin.locator('input[name="term"]').fill('Термин '+uid)
                admin.locator('select[name="kind"]').select_option('term')
                admin.locator('textarea[name="definition"]').fill('Проверенное синтетическое определение '+uid)
                assert_admin_fields(admin.locator('#dictionary-panel'))
                assert_settings_ui(admin,expect_lists=True)
                assert admin.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                admin.screenshot(path=str(out/f'a07-dictionary-admin-{width}.png'),full_page=True)
                admin.get_by_role('button',name='Подтвердить карточку').click()
                admin.get_by_text('Подтверждена · Версия 1',exact=True).wait_for(state='visible')
                entry_url=admin.url
                with SessionFactory() as db:
                    entry=db.query(DictionaryEntry).filter_by(term='Термин '+uid).one();entry_id=entry.id
                    c=db.get(ArticleCitation,citation_id)
                    save_entry(db,admin_id,term=entry.term,kind='term',definition='Другое синтетическое значение '+uid,citation_id=citation_id,expected_citation_token=citation_token(c,c.article,c.source));db.commit()
                admin.goto(urljoin(origin,admin_catalog)+'?q='+uid,wait_until='domcontentloaded')
                assert_settings_ui(admin,expect_lists=True,expect_header_action=True)
                admin.screenshot(path=str(out/f'dictionary-results-{width}.png'),full_page=True)
                edit=login(editor_ctx,editor_login);edit.goto(urljoin(origin,editor_url),wait_until='domcontentloaded')
                with editor_ctx.expect_page() as opened:edit.get_by_role('link',name='Словарные ссылки',exact=True).click()
                edit=opened.value;edit.wait_for_url(urljoin(origin,article_admin))
                edit.locator('input[name="surface"]').fill('термин')
                edit.locator('input[name="q"]').fill(uid)
                edit.get_by_role('button',name='Найти вхождения и термины').click()
                edit.get_by_role('link',name='Синтетический термин и термин. · Выбрать').click()
                selected=edit.locator('form').filter(has_text='Проверенное синтетическое определение '+uid)
                selected.get_by_role('button',name='Подтвердить это значение').wait_for(state='visible')
                assert edit.get_by_text('Другое синтетическое значение '+uid,exact=True).is_visible()
                assert_admin_fields(edit.locator('#dictionary-panel'))
                assert_settings_ui(edit,expect_lists=True)
                assert edit.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                edit.screenshot(path=str(out/f'a07-dictionary-link-{width}.png'),full_page=True)
                selected.get_by_role('button',name='Подтвердить это значение').click()
                edit.get_by_text('Подтверждено: Термин '+uid,exact=False).wait_for(state='visible')
                with SessionFactory() as db:
                    assert db.query(DictionaryLink).filter_by(article_id=article_id).count()==1
                    assert db.get(Article,article_id).content==original
                public.reload(wait_until='domcontentloaded')
                link=public.locator('.article-dictionary-link')
                link.wait_for(state='visible');assert link.count()==1
                assert public.locator('a[href="/existing"]').count()==1
                assert before==public.locator('[data-article-copy-body]').inner_text()
                link.focus()
                tip=public.locator('.article-dictionary-tip')
                tip.wait_for(state='visible');assert tip.inner_text()=='Проверенное синтетическое определение '+uid
                assert public.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                public.screenshot(path=str(out/f'a07-dictionary-tooltip-{width}.png'))
                public.keyboard.press('Escape');tip.wait_for(state='hidden')
                if engine.name=='chromium':
                    for mobile_width in (320,390,700,768):
                        public.set_viewport_size({'width':mobile_width,'height':844})
                        link.evaluate('el=>el.blur()');link.focus()
                        tip.wait_for(state='visible')
                        assert tip.evaluate('''el=>{
                            const r=el.getBoundingClientRect(),bar=document.querySelector('.mobile-nav').getBoundingClientRect();
                            const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
                            return r.top>=0&&r.bottom<=bar.top&&el.contains(hit);
                        }'''), 'Dictionary popover is covered by the fixed mobile bar'
                        box=tip.bounding_box();public.touchscreen.tap(box['x']+box['width']/2,box['y']+box['height']/2)
                        assert tip.is_visible() and public.url==urljoin(origin,public_url)
                        public.screenshot(path=str(out/f'r02-dictionary-{mobile_width}.png'))
                        if mobile_width==390:
                            # Synthetic long text exercises the actual mobile tooltip's
                            # clipping/scrolling, while leaving its persisted definition intact.
                            original_tip=tip.inner_text()
                            tip.evaluate("el=>el.textContent+=' Длинное синтетическое определение.'.repeat(120)")
                            assert tip.evaluate('el=>el.scrollHeight>el.clientHeight')
                            touch_scroll(public,tip)
                            tip.evaluate('(el,text)=>el.textContent=text',original_tip)
                        public.keyboard.press('Escape');tip.wait_for(state='hidden')
                    public.set_viewport_size({'width':width,'height':900})
                    print('R02 dictionary touch 320/390/700/768: visible, hit-test, dismissal PASS',flush=True)
                    # R03: place the real term immediately above the mobile
                    # navigation. Both taps use exactly the same coordinates,
                    # with no locator auto-scroll/re-targeting between them.
                    for mobile_width in (320,390,700,768):
                        public.set_viewport_size({'width':mobile_width,'height':844})
                        for long in (False,True):
                            public.goto(urljoin(origin,public_url),wait_until='load')
                            link.wait_for(state='visible')
                            destination=urljoin(public.url,link.get_attribute('href'))
                            link.evaluate("""el=>{
                                const spacer=document.createElement('div');spacer.style.height='800px';
                                el.parentElement.before(spacer);
                                const r=el.getBoundingClientRect(),bar=document.querySelector('.mobile-nav').getBoundingClientRect();
                                window.scrollTo({top:scrollY+r.top+r.height/2-(bar.top-25),behavior:'instant'});
                            }""")
                            if long:
                                tip.evaluate("el=>el.textContent+=' Длинное синтетическое определение.'.repeat(120)")
                            rect=link.bounding_box();point={'x':rect['x']+rect['width']/2,'y':rect['y']+rect['height']/2}
                            assert link.evaluate('(el,p)=>el.contains(document.elementFromPoint(p.x,p.y))',point)
                            public.touchscreen.tap(point['x'],point['y'])
                            tip.wait_for(state='visible')
                            assert public.url==urljoin(origin,public_url)
                            assert tip.evaluate("""el=>{
                                const r=el.getBoundingClientRect(),link=document.querySelector('.article-dictionary-link').getBoundingClientRect();
                                const search=document.querySelector('.sub_header').getBoundingClientRect(),bar=document.querySelector('.mobile-nav').getBoundingClientRect();
                                return r.top>=search.bottom-1&&r.bottom<=link.top&&r.bottom<=bar.top;
                            }"""), 'Tooltip must stay above its own near-bottom term'
                            if long:assert tip.evaluate('el=>el.scrollHeight>el.clientHeight')
                            assert link.evaluate('(el,p)=>el.contains(document.elementFromPoint(p.x,p.y))',point), 'Second tap is intercepted by tooltip'
                            public.screenshot(path=str(out/f'r03-dictionary-{mobile_width}-{long}.png'))
                            public.touchscreen.tap(point['x'],point['y'])
                            public.wait_for_url(destination)
                            public.get_by_role('heading',name='Термин '+uid,exact=True).wait_for(state='visible')
                            print(f'R03 dictionary same-coordinate two taps {mobile_width}px long={long} PASS',flush=True)
                    public.set_viewport_size({'width':width,'height':900})
                    public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                if engine.name=='chromium':
                    link.tap();tip.wait_for(state='visible')
                    # Second tap opens the real dictionary entry.
                    link.tap();public.get_by_role('heading',name='Термин '+uid,exact=True).wait_for(state='visible')
                else:
                    link.focus();public.keyboard.press('Enter')
                    public.get_by_role('heading',name='Термин '+uid,exact=True).wait_for(state='visible')
                assert public.get_by_text('Проверенное синтетическое определение '+uid,exact=True).is_visible()
                detail_url=public.url
                assert public.locator('link[rel=canonical]').get_attribute('href')==detail_url
                metadata=json.loads(public.locator('script[type="application/ld+json"]').inner_text())
                assert metadata["mainEntity"]["@type"]=="DefinedTerm"
                assert metadata["mainEntity"]["name"]=="Термин "+uid
                assert metadata["mainEntity"]["description"]=="Проверенное синтетическое определение "+uid
                links=sitemap_links()
                assert urljoin(origin,catalog_url) in links and detail_url in links

                assert public.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                public.screenshot(path=str(out/f'a07-dictionary-card-{width}.png'))
                public.goto(urljoin(origin,catalog_url)+'?q='+uid,wait_until='domcontentloaded')
                assert public.get_by_role('link',name='Термин '+uid,exact=True).count()==2
                assert "noindex" in public.locator('meta[name=robots]').get_attribute('content')
                assert public.locator('link[rel=canonical]').get_attribute('href')==urljoin(origin,catalog_url)
                assert public.locator('script[type="application/ld+json"]').count()==0
                public.goto(urljoin(origin,catalog_url)+'?page=1',wait_until='domcontentloaded')
                assert public.url==urljoin(origin,catalog_url)
                assert public.locator('link[rel=canonical]').get_attribute('href')==public.url

                public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                public.evaluate("""()=>{document.activeElement?.blur();const range=document.createRange(),body=document.querySelector('[data-article-copy-body]');range.selectNodeContents(body);let selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);}""")
                public.keyboard.press('Control+c')
                public.evaluate("""()=>{const sink=document.createElement('textarea');document.body.append(sink);sink.addEventListener('paste',e=>{window.dictionaryPaste={text:e.clipboardData.getData('text/plain'),html:e.clipboardData.getData('text/html')};e.preventDefault();});sink.focus();}""")
                public.keyboard.press('Control+v');public.wait_for_function('window.dictionaryPaste')
                clip=public.evaluate('window.dictionaryPaste')
                assert 'Синтетический термин' in clip['text'] and 'Словарная публикация '+uid in clip['text']
                assert 'Проверенное синтетическое определение' not in clip['text'] and '/dictionary/' not in clip['html'] and '/existing' in clip['html']
                # R01: a text/note change revokes warmed tooltip, listing and card without rewriting the article.
                with SessionFactory() as db:
                    c=db.get(ArticleCitation,citation_id);c.quote='Изменённая цитата '+uid;c.note='Новое примечание '+uid;db.commit()
                public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                assert public.locator('.article-dictionary-link').count()==0
                with app.test_request_context('/'):detail_url=url_for('public.dictionary_detail',entry_id=entry_id)
                assert anon.request.get(urljoin(origin,detail_url)).status==404
                assert urljoin(origin,detail_url) not in sitemap_links()
                public.goto(urljoin(origin,catalog_url)+'?q='+uid,wait_until='domcontentloaded')
                assert public.get_by_role('link',name='Термин '+uid,exact=True).count()==0
                admin.goto(entry_url,wait_until='domcontentloaded')
                assert admin.get_by_text('Новое примечание '+uid,exact=True).is_visible()
                admin.get_by_role('button',name='Подтвердить карточку').click()
                admin.get_by_text('Подтверждена · Версия 2',exact=True).wait_for(state='visible')
                assert urljoin(origin,detail_url) in sitemap_links()
                public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                assert public.locator('.article-dictionary-link').count()==0
                edit.goto(urljoin(origin,article_admin),wait_until='domcontentloaded')
                edit.locator('input[name="surface"]').fill('термин');edit.locator('input[name="q"]').fill(uid)
                edit.get_by_role('button',name='Найти вхождения и термины').click()
                edit.get_by_role('link',name='Синтетический термин и термин. · Выбрать').click()
                edit.locator('form').filter(has_text='Проверенное синтетическое определение '+uid).get_by_role('button',name='Подтвердить это значение').click()
                edit.get_by_text('Подтверждено: Термин '+uid,exact=False).wait_for(state='visible')
                public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                assert public.locator('.article-dictionary-link').count()==1
                admin.goto(entry_url,wait_until='domcontentloaded')
                admin.get_by_role('button',name='Отозвать подтверждение').click()
                admin.get_by_text('Закрыта / требуется повторная проверка',exact=False).wait_for(state='visible')
                public.goto(urljoin(origin,public_url),wait_until='domcontentloaded')
                assert public.locator('.article-dictionary-link').count()==0
                with app.test_request_context('/'):detail_url=url_for('public.dictionary_detail',entry_id=entry_id)
                assert anon.request.get(urljoin(origin,detail_url)).status==404
                assert urljoin(origin,detail_url) not in sitemap_links()
                results.append(dict(engine=engine.name,width=width,explicit_selection=True,ajax=True,keyboard=True,touch=engine.name=='chromium',copy=True,withdrawal=True,citation_snapshot=True,sitemap=True,seo_metadata=True,overflow=False))
            finally:
                anon.close();editor_ctx.close();ctx.close();browser.close()
    print('A07 dictionary browser:',json.dumps(results,ensure_ascii=False),flush=True)
