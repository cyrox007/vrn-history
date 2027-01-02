"""A15 browser acceptance: real owner upload, admin review, native player without JS fallback."""
import json
import ssl
from urllib.request import Request, urlopen
from datetime import datetime
from urllib.parse import urljoin
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright,expect
from components.models import Article,User
from database import SessionFactory
from test_article_audio import synthetic_wav
from browser_admin_settings_style import assert_settings_ui


def check_article_audio(app,origin,out,*,ignore_https_errors=False,strict_cafile=None):
    previous=app.config.get('ARTICLE_AUDIO_ENABLED',False);app.config['ARTICLE_AUDIO_ENABLED']=True
    result=[]
    try:
        with sync_playwright() as pw:
            for browser_type,width in ((pw.chromium,390),(pw.firefox,1440)):
                key=uuid4().hex[:8];password='synthetic-a15-password';data=synthetic_wav(2)
                with SessionFactory() as db:
                    owner=User.create_user(db,'a15-e-'+key,'a15-e-'+key+'@example.test',password,role='editor')
                    admin=User.create_user(db,'a15-a-'+key,'a15-a-'+key+'@example.test',password,role='admin')
                    article=Article(title='Учебная статья для аудио '+key,slug='a15-browser-'+key,content='<p>Синтетический текст для проверки доступности.</p>',status='published',author_id=owner.id)
                    db.add(article);db.commit();article_id=article.id;slug=article.slug;owner_name=owner.username;admin_name=admin.username
                with app.test_request_context('/'):
                    cabinet=url_for('admin.article_audio',article_id=article_id);edit=url_for('admin.articles_edit',article_id=article_id);login=url_for('auth.login');public=url_for('public.article_detail',article_slug=slug)
                browser=browser_type.launch(headless=True)
                def context(js=True):
                    ctx=browser.new_context(viewport={'width':width,'height':920},has_touch=width==390,java_script_enabled=js,ignore_https_errors=ignore_https_errors)
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
                    return ctx
                owner_ctx=context();admin_ctx=context();reader=context(False)
                try:
                    def sign_in(ctx,name):
                        page=ctx.new_page();page.goto(urljoin(origin,login),wait_until='domcontentloaded')
                        page.locator('input[name="username_or_email"]').fill(name);page.locator('input[name="password"]').fill(password)
                        with page.expect_navigation():page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                        return page
                    owner_page=sign_in(owner_ctx,owner_name);owner_page.goto(urljoin(origin,edit),wait_until='domcontentloaded')
                    expect(owner_page.get_by_role('link',name='Аудиоверсия')).to_be_visible()
                    owner_page.goto(urljoin(origin,cabinet),wait_until='domcontentloaded')
                    assert_settings_ui(owner_page,expect_checkboxes=True,expect_header_action=True)
                    owner_page.locator('input[name=audio]').set_input_files({'name':'synthetic.wav','mimeType':'audio/wav','buffer':data})
                    owner_page.locator('input[name=rights_confirmed]').check()
                    owner_page.get_by_role('button',name='Загрузить закрытую запись').click()
                    expect(owner_page.get_by_role('heading',name='Закрытая запись на проверке')).to_be_visible()
                    expect(owner_page.get_by_role('button',name='Подтвердить и опубликовать')).to_have_count(0)
                    reader_page=reader.new_page();reader_page.goto(urljoin(origin,public),wait_until='domcontentloaded');expect(reader_page.locator('.article__audio')).to_have_count(0)
                    admin_page=sign_in(admin_ctx,admin_name);admin_page.goto(urljoin(origin,cabinet),wait_until='domcontentloaded')
                    assert_settings_ui(admin_page,expect_checkboxes=True,expect_header_action=True)
                    admin_page.locator('input[name=review_confirmed]').check();admin_page.get_by_role('button',name='Подтвердить и опубликовать').click()
                    expect(admin_page.get_by_role('heading',name='Аудиоверсия на сайте')).to_be_visible()
                    reader_page.reload(wait_until='domcontentloaded');player=reader_page.locator('article .article__audio audio');expect(player).to_be_visible()
                    assert player.get_attribute('preload')=='none' and player.get_attribute('autoplay') is None
                    path=reader_page.get_by_role('link',name='Открыть аудиозапись отдельно').get_attribute('href');media=urljoin(origin,path)
                    response=reader.request.get(media,headers={'Range':'bytes=10-29'});assert response.status==206 and response.body()==data[10:30]
                    assert reader.request.head(media).headers['content-length']==str(len(data))
                    if strict_cafile:
                        with urlopen(Request(media,headers={'Range':'bytes=10-29'}),context=ssl.create_default_context(cafile=strict_cafile),timeout=10) as verified:
                            assert verified.status==206 and verified.read()==data[10:30]
                    assert reader_page.locator('.article__content').get_by_text('Синтетический текст для проверки доступности.').count()==1
                    # Standard HTML audio decodes and plays; no script-based custom player.
                    online=owner_ctx.new_page();online.goto(urljoin(origin,public),wait_until='domcontentloaded')
                    native=online.locator('.article__audio audio');expect(native).to_be_visible()
                    # Local headless Firefox has no audio sink; silent PCM is decoded with real clock progression when muted.
                    # Production HTML is never muted or autoplayed by this fixture.
                    if browser_type.name=='firefox':native.evaluate('(el)=>{el.muted=true}')
                    native.click(position={'x':17,'y':22})
                    if native.evaluate('(el)=>el.paused'):
                        native.evaluate('(el)=>el.play()')
                    online.wait_for_function("document.querySelector('.article__audio audio').currentTime > 0.1",timeout=12000)
                    assert native.evaluate('(el)=>Number.isFinite(el.duration) && el.duration>1.5')
                    assert online.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                    online.locator('.article__audio').screenshot(path=str(out/f'a15-public-{width}.png'))
                    assert admin_page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                    admin_page.locator('.article-audio-admin').screenshot(path=str(out/f'a15-admin-{width}.png'))
                    with SessionFactory() as db:
                        current=db.get(Article,article_id);current.content='<p>Новая редакция.</p>';current.updated_at=datetime.utcnow();db.commit()
                    assert reader.request.get(media).status==404
                    reader_page.reload(wait_until='domcontentloaded');expect(reader_page.locator('.article__audio')).to_have_count(0)
                    admin_page.reload(wait_until='domcontentloaded');expect(admin_page.get_by_role('heading',name='Прежняя аудиоверсия (скрыта)')).to_be_visible()
                    admin_page.get_by_role('button',name='Отозвать запись и очистить файл').click();expect(admin_page.get_by_role('heading',name='Последние решения')).to_be_visible()
                    assert_settings_ui(admin_page,expect_lists=True,expect_checkboxes=True)
                    assert reader.request.get(media).status==404
                    result.append({'browser':browser_type.name,'width':width,'owner_upload':True,'admin_review':True,'native_playback':True,'headless_muted':browser_type.name=='firefox','no_js':True,'range':True,'stale_hidden':True,'withdrawal':True})
                finally:reader.close();admin_ctx.close();owner_ctx.close();browser.close()
    finally:app.config['ARTICLE_AUDIO_ENABLED']=previous
    print('A15 article audio browser:',json.dumps(result,ensure_ascii=False),flush=True)
