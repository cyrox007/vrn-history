"""Real admin entry point on isolated PG, Chromium/Firefox, local TLS fake."""
from urllib.parse import urljoin
from unittest.mock import patch, Mock
from uuid import uuid4

from flask import url_for
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select

from components.models import SystemMailSettings, User, UserActivity
from database import SessionFactory
from services.system_mail import pinned_factories, row_values
from smtp_fake_local import HOST, fake_tls_smtp
from test_system_mail_transport import system_env
from browser_admin_settings_style import assert_settings_ui
from browser_admin_fields import assert_admin_fields


def check_system_mail(app, origin, out):
    with app.test_request_context('/'):
        route=url_for('admin.system_mail');login_route=url_for('auth.login')
    with sync_playwright() as runtime:
        for engine,width in ((runtime.chromium,390),(runtime.firefox,1440)):
            suffix=uuid4().hex[:8];email=f'smtp-admin-{suffix}@example.test';password='synthetic-password'
            with SessionFactory() as db:
                admin=User.create_user(db,'smtp-admin-'+suffix,email,password,role='admin')
                editor=User.create_user(db,'smtp-editor-'+suffix,'smtp-editor-'+suffix+'@example.test',password,role='editor')
                row=db.get(SystemMailSettings,1);original={**row_values(row),'revision':row.revision,'last_test_at':row.last_test_at}
                db.commit();admin_id,admin_login,editor_login=admin.id,admin.username,editor.username
            browser=engine.launch(headless=True);ctx=browser.new_context(viewport={'width':width,'height':900});other=browser.new_context(viewport={'width':width,'height':900})
            for context in (ctx,other):context.route('**/*',lambda r:r.continue_() if r.request.url.startswith(origin+'/') else r.abort())
            def login(context,username):
                page=context.new_page();page.goto(urljoin(origin,login_route),wait_until='domcontentloaded')
                page.locator('input[name="username_or_email"]').fill(username);page.locator('input[name="password"]').fill(password)
                with page.expect_navigation():page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                return page
            try:
                with patch.dict('os.environ',system_env(SYSTEM_SMTP_TEST_RECIPIENT=email)):
                    page=login(ctx,admin_login);response=page.goto(urljoin(origin,route),wait_until='load')
                    assert response.ok and response.headers['cache-control']=='private, no-store'
                    expect(page.get_by_role('heading',name='Системная почта',exact=True)).to_be_visible()
                    assert page.locator('a[href="'+route+'"]').count()==1
                    assert_settings_ui(page,expect_lists=True,expect_checkboxes=True)
                    assert_admin_fields(page.locator('.admin-page'))
                    page.screenshot(path=str(out/f'system-mail-disabled-{width}.png'),full_page=True)
                    assert not page.locator('input[type=password]').count()
                    assert 'synthetic-mail-password' not in page.content() and 'synthetic-mail-user' not in page.content()
                    expect(page.get_by_role('button',name='Отправить контрольное письмо')).to_be_disabled()
                    stale=ctx.new_page();stale.goto(urljoin(origin,route),wait_until='domcontentloaded')
                    page.get_by_label('SMTP-сервер',exact=True).fill(HOST)
                    page.get_by_label('Адрес отправителя',exact=True).fill('sender@example.test')
                    page.get_by_label('Использовать системную почту').check()
                    with page.expect_navigation():page.get_by_role('button',name='Сохранить',exact=True).click()
                    expect(page.get_by_label('SMTP-сервер',exact=True)).to_have_value(HOST)
                    expect(page.get_by_label('Использовать системную почту')).to_be_checked()
                    assert_settings_ui(page,expect_lists=True,expect_checkboxes=True)
                    stale.get_by_label('SMTP-сервер',exact=True).fill('stale.example.test')
                    with stale.expect_navigation() as denied:stale.get_by_role('button',name='Сохранить',exact=True).click()
                    assert denied.value.status==409
                    expect(stale.get_by_role('alert')).to_contain_text('Настройки уже изменились')
                    expect(stale.get_by_label('SMTP-сервер',exact=True)).to_have_value(HOST)
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                    page.screenshot(path=str(out/f'system-mail-admin-{width}.png'),full_page=True)
                    # Route must send only after explicit confirmation; use a
                    # real local TLS server, not a production route or secret.
                    with fake_tls_smtp() as (port,tls,received,auth,names):
                        ssl_factory,_=pinned_factories('127.0.0.1')
                        def local_ssl(host,ignored_port,**kwargs):
                            assert host==HOST and ignored_port==465
                            return ssl_factory(host,port,**kwargs)
                        factory=Mock(side_effect=local_ssl)
                        with patch('services.system_mail.transport_factories',return_value=(factory,Mock(side_effect=AssertionError('plaintext')))),patch('services.thematic_smtp.ssl.create_default_context',return_value=tls):
                            page.get_by_label('Подтверждаю отправку одного контрольного письма').check()
                            with page.expect_navigation():page.get_by_role('button',name='Отправить контрольное письмо').click()
                            expect(page.get_by_text('SMTP-сервер принял контрольное письмо.',exact=False)).to_be_visible()
                            assert len(received)==len(auth)==factory.call_count==1 and names==[HOST]
                            assert received[0][1]==(f'<{email}>'.encode(),)
                            page.get_by_label('Подтверждаю отправку одного контрольного письма').check()
                            with page.expect_navigation() as cooldown:page.get_by_role('button',name='Отправить контрольное письмо').click()
                            assert cooldown.value.status==429 and factory.call_count==1
                    unauthorized=login(other,editor_login);unauthorized.goto(urljoin(origin,route),wait_until='domcontentloaded')
                    assert unauthorized.url!=urljoin(origin,route) and not unauthorized.locator('#system-mail-settings-form').count()
                    with SessionFactory() as db:
                        row=db.get(SystemMailSettings,1);assert row.enabled and row.host==HOST and row.revision==original['revision']+1
                        events=db.scalars(select(UserActivity).where(UserActivity.user_id==admin_id,UserActivity.action.like('settings.system_mail.%')).order_by(UserActivity.id)).all()
                        assert [event.action for event in events]==['settings.system_mail.update','settings.system_mail.test','settings.system_mail.test_result']
                        assert events[-1].changes['outcome']=='accepted' and 'synthetic-mail-password' not in repr([e.changes for e in events])
                    print(f'System mail {engine.name} {width}px: ACL, real admin save, stale CAS, no secret, actual local TLS test, cooldown PASS',flush=True)
            finally:
                ctx.close();other.close();browser.close()
                with SessionFactory() as db:
                    row=db.get(SystemMailSettings,1)
                    for field,value in original.items():setattr(row,field,value)
                    db.commit()
