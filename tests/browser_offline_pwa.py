"""Real installed service worker, offline public text, reconnect withdrawal and logout."""
from uuid import uuid4
from threading import Thread
import socket
from werkzeug.serving import make_server, WSGIRequestHandler
from urllib.parse import urljoin
from flask import url_for
from playwright.sync_api import sync_playwright, Error
from database import SessionFactory
from components.models import Article,User,ThematicEmailPreference,ThematicEmailDelivery


def check_offline_pwa(app,origin,out):
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];password='synthetic-password';title='Офлайн свидетельство '+uid;second_title='Вторая статья '+uid
            with SessionFactory() as db:
                user=User.create_user(db,'pwa-'+uid,'pwa-'+uid+'@example.test',password,role='editor')
                researcher=User.create_user(db,'pwa-reader-'+uid,'pwa-reader-'+uid+'@example.test',password,role='researcher')
                researcher_id=researcher.id;researcher_username=researcher.username
                article=Article(title=title,slug='pwa-'+uid,status='published',content='<p>Публичный текст '+uid+'</p><div hidden>SECRET-HIDDEN</div>',author_id=user.id)
                second=Article(title=second_title,slug='pwa-two-'+uid,status='published',content='<p>Второй открытый текст</p>',author_id=user.id)
                draft=Article(title='СЕКРЕТНЫЙ ЧЕРНОВИК',slug='pwa-draft-'+uid,status='draft',content='<p>SECRET-DRAFT</p>',author_id=user.id)
                # Distinct lexical titles ensure an unavailable snapshot is
                # checked BEFORE two articles with concrete live outcomes.
                partial=[Article(title=prefix+' '+uid,slug='pwa-partial-'+str(i)+'-'+uid,
                    status='published',content='<p>Старый снимок '+str(i)+' '+uid+'</p>',author_id=user.id)
                    for i,prefix in enumerate(('А временно недоступна','Б отозванная','В обновлённая'))]
                db.add_all([article,second,draft,*partial]);db.commit();aid=article.id;slug=article.slug;second_slug=second.slug;draft_slug=draft.slug;username=user.username
                partial_ids=[x.id for x in partial];partial_slugs=[x.slug for x in partial];partial_titles=[x.title for x in partial]
            with app.test_request_context('/'):
                login=url_for('auth.login');dashboard=url_for('admin.dashboard')
            # Playwright Firefox's context.set_offline rejects navigation at
            # the browser channel before dispatching SW fetch (NS_ERROR_OFFLINE).
            # In Firefox instead cut the separate local server's TCP connection;
            # the browser still controls the document, real network fetch fails,
            # and the cached shell must work without the server.
            gate={'offline':False,'unavailable':set(),'snapshots':[]};old_origin=app.config['PUBLIC_BASE_URL']
            class OutageHandler(WSGIRequestHandler):
                def run_wsgi(self):
                    if gate['offline']:
                        self.close_connection=True
                        try:self.connection.shutdown(socket.SHUT_RDWR)
                        except OSError:pass
                        return
                    return super().run_wsgi()
            # This dedicated test origin blocks every external resource before
            # the browser can connect, including a request bypassing page.route
            # because a service worker controls the page. No telemetry/CDN.
            policy="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; worker-src 'self'; manifest-src 'self'; frame-src 'none'; form-action 'self'; base-uri 'none'"
            def local_only(environ,start_response):
                def start(status,headers,exc_info=None):
                    return start_response(status,headers+[('Content-Security-Policy',policy),('X-DNS-Prefetch-Control','off')],exc_info)
                path=environ['PATH_INFO']
                if path.startswith('/offline/v1/articles/'):
                    candidate=path.rsplit('/',1)[1]
                    gate['snapshots'].append(candidate)
                    if candidate in gate['unavailable']:
                        start('503 Service Unavailable',[('Content-Type','text/plain'),('Cache-Control','no-store')])
                        return [b'Synthetic temporary outage']
                return app(environ,start)
            server=make_server('127.0.0.1',0,local_only,threaded=True,request_handler=OutageHandler)
            test_origin=f'http://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=test_origin
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            browser=engine.launch(headless=True);ctx=browser.new_context(viewport={'width':width,'height':920},service_workers='allow')
            def network(offline):
                if engine.name=='chromium':ctx.set_offline(offline)
                else:gate['offline']=offline
            ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(test_origin+'/') else r.abort())
            try:
                page=ctx.new_page();page.goto(test_origin+'/article/'+slug,wait_until='domcontentloaded')
                # A changed offline-reader JS must replace only its own old
                # shell cache. The IndexedDB schema/storage is unchanged.
                page.evaluate("async()=>{await caches.open('vrn-public-offline-shell-v1');await caches.open('vrn-public-offline-shell-v2');await caches.open('fixture-unrelated')}")
                page.get_by_role('button',name='Сохранить для офлайн-чтения').click()
                page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for(timeout=20000)
                page.wait_for_function("async()=>{const keys=await caches.keys();return !keys.includes('vrn-public-offline-shell-v1')&&!keys.includes('vrn-public-offline-shell-v2')&&keys.includes('fixture-unrelated')&&keys.includes('vrn-public-offline-shell-v3')}")
                page.goto(test_origin+'/offline/#'+slug);page.get_by_role('heading',name=title).wait_for();assert page.get_by_text('Публичный текст '+uid,exact=True).is_visible()
                assert 'SECRET-HIDDEN' not in page.content();assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                assert page.evaluate('''async()=>{const cache=await caches.open('vrn-public-offline-shell-v3');return (await cache.keys()).every(r=>['/offline/','/static/js/offline-reading.js','/static/css/offline-reading.css'].includes(new URL(r.url).pathname))}''')
                assert page.evaluate('''async url=>(await fetch(url,{credentials:'omit',cache:'no-store'})).status''',test_origin+'/offline/v1/articles/'+draft_slug)==404
                network(True)
                previous=page;page=ctx.new_page();page.goto(test_origin+'/offline/#'+slug,wait_until='domcontentloaded');previous.close();page.get_by_role('heading',name=title).wait_for(timeout=15000)
                assert page.get_by_text('Публичный текст '+uid,exact=True).is_visible()
                page.wait_for_function("/отзыв публикаци/i.test(document.querySelector('[data-offline-status]').textContent)",timeout=15000)
                assert page.evaluate('''async url=>{try{await fetch(url,{credentials:'omit',cache:'no-store'});return false;}catch(_){return true;}}''',test_origin+'/offline/v1/articles/'+slug), 'Offline snapshot network request must fail'
                page.screenshot(path=str(out/f'a12-offline-reader-{width}.png'),full_page=True)
                # Normal admin is never served from the PWA shell while offline.
                denied=ctx.new_page()
                try:
                    try:
                        response=denied.goto(urljoin(test_origin,dashboard),wait_until='domcontentloaded',timeout=8000)
                        assert not response or response.status!=200, 'Admin must not be served while offline'
                    except Error:pass
                finally:denied.close()
                page.get_by_role('heading',name=title).wait_for()
                with SessionFactory() as db:db.get(Article,aid).status='draft';db.commit()
                assert page.get_by_text('Публичный текст '+uid,exact=True).is_visible()
                network(False)
                if engine.name=='firefox':page.get_by_role('button',name='Проверить актуальность').click()
                page.get_by_text('Недоступные или отозванные материалы удалены:',exact=False).wait_for(timeout=15000)
                assert not page.get_by_role('heading',name=title).is_visible();assert 'Публичный текст '+uid not in page.content()
                # A first 503 must not leave the later withdrawn copy
                # in IndexedDB or prevent refreshing a third published copy.
                for part in partial_slugs:
                    page.goto(test_origin+'/article/'+part)
                    page.get_by_role('button',name='Сохранить для офлайн-чтения').click()
                    page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for()
                read_packets='''()=>new Promise((resolve,reject)=>{const req=indexedDB.open('vrn-public-offline-v1',1);req.onsuccess=()=>{const db=req.result,tx=db.transaction('articles','readonly'),get=tx.objectStore('articles').getAll();get.onsuccess=()=>resolve(get.result);tx.oncomplete=()=>db.close();tx.onerror=reject;};req.onerror=reject;})'''
                before={row['slug']:row for row in page.evaluate(read_packets)}
                assert set(before)==set(partial_slugs)
                with SessionFactory() as db:
                    db.get(Article,partial_ids[1]).status='draft'
                    db.get(Article,partial_ids[2]).content='<p>Новый опубликованный текст '+uid+'</p>'
                    db.commit()
                gate['unavailable'].add(partial_slugs[0]);gate['snapshots'].clear()
                page.goto(test_origin+'/offline/#'+partial_slugs[2])
                page.get_by_text('Не все сохранённые материалы удалось проверить.',exact=False).wait_for(timeout=15000)
                assert 'Недоступные или отозванные материалы удалены: 1.' in page.locator('[data-offline-status]').inner_text()
                assert gate['snapshots']==partial_slugs,gate['snapshots']
                after={row['slug']:row for row in page.evaluate(read_packets)}
                assert after[partial_slugs[0]]==before[partial_slugs[0]],'503 must not renew TTL'
                assert partial_slugs[1] not in after
                assert not page.get_by_role('link',name=partial_titles[1],exact=True).count()
                assert after[partial_slugs[2]]['text']=='Новый опубликованный текст '+uid
                assert page.get_by_text('Новый опубликованный текст '+uid,exact=True).is_visible()
                gate['unavailable'].clear()
                page.locator('[data-offline-clear]').click()
                page.get_by_text('Сохранённых статей нет.',exact=True).wait_for()
                # Valid 200 followed by an IndexedDB quota/transaction failure
                # is not publication withdrawal. Continue through later copies.
                with SessionFactory() as db:
                    db.get(Article,partial_ids[1]).status='published';db.commit()
                for part in partial_slugs:
                    page.goto(test_origin+'/article/'+part)
                    page.get_by_role('button',name='Сохранить для офлайн-чтения').click()
                    page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for()
                before_quota={row['slug']:row for row in page.evaluate(read_packets)}
                with SessionFactory() as db:
                    db.get(Article,partial_ids[0]).content='<p>Не удалось записать новый текст '+uid+'</p>'
                    db.get(Article,partial_ids[1]).status='draft'
                    db.get(Article,partial_ids[2]).content='<p>После сбоя записан текст '+uid+'</p>'
                    db.commit()
                import json
                ctx.add_init_script('''(() => {
                    if(location.pathname!=='/offline/')return;
                    const slug='''+json.dumps(partial_slugs[0])+''',original=IDBObjectStore.prototype.put;
                    IDBObjectStore.prototype.put=function(value,...args){
                        if(this.name==='articles'&&value.slug===slug){
                            window.__quotaWriteAttempts=(window.__quotaWriteAttempts||0)+1;
                            this.transaction.abort();
                            throw new DOMException('Synthetic quota failure','QuotaExceededError');
                        }
                        return original.call(this,value,...args);
                    };
                })()''')
                gate['snapshots'].clear()
                page.goto(test_origin+'/offline/#'+partial_slugs[0])
                page.get_by_text("Недоступные или отозванные материалы удалены:",exact=False).wait_for(timeout=15000)
                assert page.evaluate('window.__quotaWriteAttempts')==1
                assert gate['snapshots']==partial_slugs,gate['snapshots']
                status=page.locator('[data-offline-status]').inner_text()
                after_quota={row['slug']:row for row in page.evaluate(read_packets)}
                assert after_quota.get(partial_slugs[0])==before_quota[partial_slugs[0]],f'Quota failure lost or changed old packet: {status}'
                assert 'Не удалось записать обновлённые снимки: 1.' in status,status
                assert 'Недоступные или отозванные материалы удалены: 1.' in status,status
                assert 'Не все сохранённые материалы удалось проверить.' not in status,status
                assert partial_slugs[1] not in after_quota
                assert after_quota[partial_slugs[2]]['text']=='После сбоя записан текст '+uid
                assert page.get_by_text(before_quota[partial_slugs[0]]['text'],exact=True).is_visible()
                assert not page.get_by_role('link',name=partial_titles[1],exact=True).count()
                page.locator('[data-offline-clear]').click()
                page.get_by_text('Сохранённых статей нет.',exact=True).wait_for()
                # New copy and expiry under offline conditions.
                page.goto(test_origin+'/article/'+second_slug);page.get_by_role('button',name='Сохранить для офлайн-чтения').click();page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for()
                network(True);page.goto(test_origin+'/offline/#'+second_slug);page.get_by_role('heading',name=second_title).wait_for()
                page.evaluate('''slug=>new Promise((resolve,reject)=>{const req=indexedDB.open('vrn-public-offline-v1',1);req.onsuccess=()=>{const db=req.result,tx=db.transaction('articles','readwrite'),store=tx.objectStore('articles'),get=store.get(slug);get.onsuccess=()=>{const r=get.result;r.expires_at=Date.now()-1;store.put(r)};tx.oncomplete=()=>{db.close();resolve()};tx.onerror=reject;};req.onerror=reject;})''',second_slug)
                page.reload();page.get_by_text('Сохранённых статей нет.',exact=True).wait_for();assert not page.get_by_role('heading',name=second_title).is_visible()
                network(False);page.goto(test_origin+'/article/'+second_slug);page.get_by_role('button',name='Сохранить для офлайн-чтения').click();page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for()
                page.goto(urljoin(test_origin,login));page.locator('input[name="username_or_email"]').fill(username);page.locator('input[name="password"]').fill(password)
                with page.expect_navigation():page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.locator('.header-user summary').click();page.get_by_role('button',name='Выйти из панели').click();page.locator('input[name="username_or_email"]').wait_for()
                page.goto(test_origin+'/offline/#'+second_slug);page.get_by_text('Сохранённых статей нет.',exact=True).wait_for();assert not page.get_by_role('heading',name=second_title).is_visible()
                # Combined A10/A12/#146: a non-editor can manage their
                # own explicit consent and logout still clears offline data.
                page.goto(test_origin+'/article/'+second_slug)
                page.get_by_role('button',name='Сохранить для офлайн-чтения').click()
                page.get_by_text('Текст сохранён для чтения офлайн (до 72 часов).',exact=True).wait_for()
                page.goto(urljoin(test_origin,login))
                page.locator('input[name="username_or_email"]').fill(researcher_username)
                page.locator('input[name="password"]').fill(password)
                with page.expect_navigation():
                    page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.get_by_role('heading',name='Кабинет исследователя').wait_for()
                assert page.locator('[data-researcher-role]').is_visible()
                assert page.locator(f'a[href="{dashboard}"]').count()==0
                page.get_by_role('heading',name='Тематические уведомления').wait_for()
                page.get_by_role('button',name='Разрешить тематические письма').click()
                page.get_by_text('Письма по сохранённым подпискам: согласие включено.',exact=False).wait_for()
                with SessionFactory() as db:
                    assert db.get(ThematicEmailPreference,researcher_id).enabled
                    assert db.query(ThematicEmailDelivery).filter_by(owner_id=researcher_id).count()==0
                page.get_by_role('button',name='Отписаться').click()
                page.get_by_text('Письма по сохранённым подпискам: выключено.',exact=False).wait_for()
                with SessionFactory() as db:
                    assert not db.get(ThematicEmailPreference,researcher_id).enabled
                page.locator('.header-user summary').click()
                page.get_by_role('button',name='Выйти из кабинета').click()
                page.locator('input[name="username_or_email"]').wait_for()
                page.goto(test_origin+'/offline/#'+second_slug)
                page.get_by_text('Сохранённых статей нет.',exact=True).wait_for()
                assert not page.get_by_role('heading',name=second_title).is_visible()
                assert page.evaluate('''async()=>{const cache=await caches.open('vrn-public-offline-shell-v3');const keys=await cache.keys();return keys.length===3&&keys.every(r=>['/offline/','/static/js/offline-reading.js','/static/css/offline-reading.css'].includes(new URL(r.url).pathname))}''')
            finally:
                network(False);ctx.close();browser.close()
                server.shutdown();thread.join();app.config['PUBLIC_BASE_URL']=old_origin
    print('A12 PWA Chromium390 network-offline/Firefox1440 local TCP outage PASS; service worker, TTL, partial 503/withdrawal/update, quota abort/TTL/withdrawal/update, editor and researcher logout, explicit researcher consent (no transport)',flush=True)
