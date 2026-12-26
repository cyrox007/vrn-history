"""External consumer fixture with a cross-origin, scriptless iframe."""
from flask import Flask,Response
from threading import Thread
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright
from database import SessionFactory
from components.models import Article
from test_historical_calendar_postgres import calendar_fixture


def check_public_api(app,origin,out):
    with SessionFactory() as db:
        suffix,article,entity,citation_article,claim=calendar_fixture(db);claim('ordination',1900,1,1)
        article_id=article.id;slug=entity.slug;title=article.title;db.commit()
    consumer=Flask('churchcms-fixture')
    @consumer.get('/')
    def view():
        return Response(f'<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Локальный потребитель ChurchCMS</title><h1>Локальный потребитель ChurchCMS</h1><iframe title="Биография" sandbox="allow-popups allow-popups-to-escape-sandbox" src="{origin}/widgets/v1/people/{slug}" style="width:100%;height:650px;border:0"></iframe>',mimetype='text/html')
    server=make_server('127.0.0.1',0,consumer,threaded=True);consumer_origin=f'http://127.0.0.1:{server.server_port}';thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as pw:
            for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
                browser=engine.launch(headless=True);ctx=browser.new_context(viewport={'width':width,'height':920})
                ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith((origin+'/',consumer_origin+'/')) else r.abort())
                try:
                    page=ctx.new_page();page.goto(consumer_origin+'/');frame=page.frame_locator('iframe');frame.get_by_role('heading',name='Биография').wait_for()
                    assert frame.get_by_role('link',name=title).first.is_visible();assert frame.get_by_text('Подтверждено',exact=False).first.is_visible()
                    assert frame.locator('script,form').count()==0
                    assert frame.locator('html').evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
                    page.screenshot(path=str(out/f'a11-embedded-widget-{width}.png'),full_page=True)
                    # Real cross-origin browser CORS, without credentials.
                    data=page.evaluate('''async (url)=>{const r=await fetch(url,{credentials:'omit'});return {status:r.status,body:await r.json()}}''',origin+'/api/v1/people/'+slug)
                    assert data['status']==200 and data['body']['version']=='v1' and data['body']['data']['entity']['name']==title
                    assert 'ЗАКРЫТЫЙ ТЕКСТ' not in str(data)
                    if width==1440:
                        with SessionFactory() as db:db.get(Article,article_id).status='draft';db.commit()
                        page.reload();page.frame_locator('iframe').get_by_role('heading',name='Биография').wait_for(state='detached')
                        assert page.evaluate('''async url=>(await fetch(url,{credentials:'omit'})).status''',origin+'/api/v1/people/'+slug)==404
                finally:ctx.close();browser.close()
    finally:server.shutdown();thread.join()
    print('A11 embedded widget and cross-origin API Chromium390/Firefox1440 PASS',flush=True)
