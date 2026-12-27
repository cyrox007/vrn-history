"""Actual HTTPS browser + PostgreSQL + Redis A18, no external tracker traffic.

Only a dedicated synthetic local browser database is accepted. A fake external
script response is intercepted by Playwright; no request reaches Yandex.
"""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from sqlalchemy import select, func
from werkzeug.serving import make_server

from app import create_app
from components.models import Article
from components.models.article import ArticleView
from database import SessionFactory, engine
from setting import config


def count(article_id):
    with SessionFactory() as db:
        return db.scalar(select(func.count(ArticleView.id)).where(ArticleView.article_id==article_id))


def wait_count(page, article_id, expected):
    end = monotonic()+8
    while count(article_id)!=expected and monotonic()<end:
        page.wait_for_timeout(25)
    assert count(article_id)==expected


def wait_hits(page, hits, expected):
    end = monotonic()+5
    while len(hits)<expected and monotonic()<end:
        page.wait_for_timeout(20)
    assert len(hits)==expected


def main():
    if (os.getenv("RUN_ANALYTICS_BROWSER")!="1" or engine.url.get_backend_name()!="postgresql"
        or engine.url.database!="vrn_history_browser" or engine.url.host not in ("localhost","127.0.0.1")):
        raise RuntimeError("Run only on dedicated local synthetic analytics browser stand")
    assert config.redis.ping()
    prefix="a18-browser:"+uuid4().hex
    with SessionFactory() as db:
        article=Article(title="Синтетическое чтение A18", slug="a18-browser-"+uuid4().hex, status="published",
                        content="<p>Учебная статья.</p>" * 80)
        db.add(article);db.flush();article_id,slug=article.id,article.slug;db.commit()
    app=create_app()
    app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=False, CACHE_KEY_PREFIX=prefix,
                      ANALYTICS_FIRST_PARTY_ENABLED=True, ANALYTICS_YANDEX_ENABLED=True,
                      ANALYTICS_YANDEX_COUNTER_ID="123456", CANONICAL_HOST_REDIRECT_ENABLED=False)
    try:
        with TemporaryDirectory(prefix="a18-browser-tls-") as work:
            cert,key=Path(work)/"cert.pem",Path(work)/"key.pem"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1",
                            "-keyout",str(key),"-out",str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            server=make_server("127.0.0.1",0,app,threaded=True,ssl_context=(str(cert),str(key)))
            origin=f"https://127.0.0.1:{server.server_port}"
            app.config["PUBLIC_BASE_URL"]=origin
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                with sync_playwright() as pw:
                    for browser_engine,width in ((pw.chromium,390),(pw.firefox,1440)):
                        browser=browser_engine.launch()
                        hits=[]; posted=[]
                        def install_interception(ctx):
                            def route(r):
                                url=r.request.url
                                if url.startswith(origin+"/"):
                                    if url.endswith("/special/track-view"):
                                        posted.append((r.request.post_data_json,r.request.all_headers()))
                                    r.continue_()
                                elif url=="https://mc.yandex.ru/metrika/tag.js?id=123456":
                                    hits.append(url)
                                    r.fulfill(status=200,content_type="application/javascript",
                                              body="// synthetic local stub; no tracker is executed")
                                else:
                                    r.abort()
                            ctx.route("**/*",route)
                        ctx=browser.new_context(viewport={"width":width,"height":920},ignore_https_errors=True)
                        install_interception(ctx)
                        try:
                            initial=count(article_id)
                            page=ctx.new_page()
                            url=origin+"/article/"+slug
                            page.goto(url)
                            expect(page.get_by_role("heading",name="Синтетическое чтение A18")).to_be_visible()
                            assert page.evaluate("window.isSecureContext")
                            assert not hits and not posted
                            page.goto(origin+"/")
                            assert count(article_id)==initial
                            page.goto(url)
                            page.locator("#analytics-preferences summary").click()
                            expect(page.locator("#analytics-first-party")).not_to_be_checked()
                            expect(page.locator("#analytics-yandex")).not_to_be_checked()
                            page.locator("#analytics-first-party").check()
                            page.locator("#analytics-save").click()
                            assert page.evaluate("JSON.parse(localStorage.getItem('vrn-analytics-consent-v1'))")=={"first":True,"external":False}
                            page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
                            page.goto(origin+"/")
                            wait_count(page,article_id,initial+1)
                            assert len(posted)==1 and not hits
                            payload,headers=posted[0]
                            assert set(payload)=={"article_id","duration","scroll_depth","device_type","event_nonce"}
                            assert payload["article_id"]==article_id and payload["device_type"]==("mobile" if width==390 else "desktop")
                            assert "cookie" not in headers and "referer" not in headers
                            with SessionFactory() as db:
                                row=db.scalar(select(ArticleView).where(ArticleView.article_id==article_id).order_by(ArticleView.id.desc()))
                                assert all(getattr(row,field) is None for field in ("ip_address","user_agent","referrer","session_id","country","city","browser","os"))
                                assert row.viewed_at.minute==row.viewed_at.second==row.viewed_at.microsecond==0
                            # Independent external choice cannot implicitly activate first-party.
                            page.goto(url)
                            page.locator("#analytics-preferences summary").click()
                            page.locator("#analytics-first-party").uncheck()
                            page.locator("#analytics-yandex").check()
                            with page.expect_request("https://mc.yandex.ru/metrika/tag.js?id=123456"):
                                page.locator("#analytics-save").click()
                            wait_hits(page,hits,1)
                            options=page.evaluate("window.ym.a[0][2]")
                            assert not any(options[name] for name in ("webvisor","clickmap","trackLinks","ecommerce"))
                            # Query URLs never load external analytics even when consented.
                            page.goto(url+"?fixture=private")
                            page.wait_for_load_state("networkidle")
                            assert len(hits)==1
                            page.goto(origin+"/article/not-a-real-a18-article")
                            page.wait_for_load_state("networkidle")
                            assert len(hits)==1
                            page.goto(url+"?fixture=private")
                            page.locator("#analytics-preferences summary").click()
                            page.locator("#analytics-reject").click()
                            page.goto(url)
                            assert len(hits)==1 and len(posted)==1 and count(article_id)==initial+1
                            # An actively loaded tag must be retracted on revocation.
                            page.locator("#analytics-preferences summary").click()
                            page.locator("#analytics-yandex").check()
                            with page.expect_request("https://mc.yandex.ru/metrika/tag.js?id=123456"):
                                page.locator("#analytics-save").click()
                            wait_hits(page,hits,2)
                            # Simulate denied preference writes during withdrawal.
                            # Removal/negative tab guard must prevent a stale true grant.
                            page.evaluate("""() => {const old=Storage.prototype.setItem; Storage.prototype.setItem=function(key,value){if(key==='vrn-analytics-consent-v1') throw new Error('fixture quota'); return old.call(this,key,value);};}""")
                            with page.expect_navigation():
                                page.locator("#analytics-reject").click()
                            assert not page.evaluate("typeof window.ym === 'function'") and len(hits)==2
                            assert all(cookie["name"]!="view_session_id" for cookie in ctx.cookies())
                        finally:
                            ctx.close()
                        # GPC blocks even pre-existing explicit stored preferences.
                        protected=browser.new_context(viewport={"width":width,"height":920},ignore_https_errors=True)
                        install_interception(protected)
                        protected.add_init_script("""Object.defineProperty(navigator,'globalPrivacyControl',{value:true});
                            localStorage.setItem('vrn-analytics-consent-v1',JSON.stringify({first:true,external:true}));""")
                        try:
                            page=protected.new_page()
                            page.goto(url)
                            expect(page.locator("#analytics-first-party")).to_be_disabled()
                            expect(page.locator("#analytics-yandex")).to_be_disabled()
                            page.goto(origin+"/")
                            assert len(hits)==2 and len(posted)==1 and count(article_id)==initial+1
                        finally:
                            protected.close();browser.close()
                        print(f"A18 HTTPS {browser_engine.name} {width}px: default-off, first-party opt-in, independent external stub, revocation and GPC PASS",flush=True)
            finally:
                server.shutdown();thread.join();server.server_close()
    finally:
        with SessionFactory() as db:
            db.query(ArticleView).filter(ArticleView.article_id==article_id).delete(synchronize_session=False)
            db.query(Article).filter(Article.id==article_id).delete(synchronize_session=False)
            db.commit()
        keys=list(config.redis.scan_iter(prefix+":analytics-a18:*"))
        if keys:config.redis.delete(*keys)


if __name__=="__main__":
    main()
