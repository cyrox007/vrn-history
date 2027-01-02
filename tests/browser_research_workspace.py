"""A10 browser tests through the public entry, existing login and actual AJAX UI."""
from uuid import uuid4
from urllib.parse import urljoin
from flask import url_for
from playwright.sync_api import sync_playwright
from components.models import Article,ArticleCitation,ArticleProfile,HistoricalEntity,ResearchSource,ResearchSuggestion,ResearchWorkspaceItem,User
from database import SessionFactory
from browser_admin_settings_style import assert_settings_ui


def check_research_workspace(app,origin,out,role="editor"):
    with sync_playwright() as pw:
        for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
            uid=uuid4().hex[:8];password='synthetic-password'
            with SessionFactory() as db:
                user=User.create_user(db,'workspace-'+uid,'workspace-'+uid+'@example.test',password,role=role)
                other=User.create_user(db,'workspace-admin-'+uid,'workspace-admin-'+uid+'@example.test',password,role='admin')
                article=Article(title='Материал кабинета '+uid,slug='workspace-'+uid,status='published',content='<p>Тестовый материал.</p>',author_id=other.id)
                entity=HistoricalEntity(kind='person',slug='workspace-person-'+uid,canonical_name='Материал кабинета '+uid,primary_article=article)
                article.profile=ArticleProfile(entity=entity,kind='person')
                db.add(ResearchWorkspaceItem(owner_id=user.id,kind='subscription',title='Тема для приёмки',text='',filters={'q':'Материал кабинета '+uid,'kind':'person'}))
                source=ResearchSource(title='Синтетический источник '+uid,source_type='archive',fingerprint=uuid4().hex)
                db.add(ArticleCitation(article=article,source=source,pages='1'));db.commit();username=user.username;othername=other.username;article_slug=article.slug;article_id=article.id;source_id=source.id
            with app.test_request_context('/'):
                article_path=url_for('public.article_detail',article_slug=article_slug);workspace_path=url_for('researcher.workspace');login_path=url_for('auth.login')
            browser=engine.launch(headless=True);ctx=browser.new_context(viewport={'width':width,'height':920})
            ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin) else route.abort())
            try:
                page=ctx.new_page();page.goto(urljoin(origin,article_path));page.get_by_role('link',name='Сохранить в кабинет или предложить дополнение').click()
                page.locator('input[name="username_or_email"]').fill(username);page.locator('input[name="password"]').fill(password)
                with page.expect_navigation():page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.get_by_role('heading',name='Кабинет исследователя').wait_for()
                recommendations=page.locator('#workspace-recommendations');recommendations.get_by_role('link',name='Материал кабинета '+uid,exact=True).wait_for()
                assert_settings_ui(page,scope='#workspace-recommendations',expect_lists=True)
                page.locator('summary').filter(has_text='Избранное').first.click()
                form=page.locator('form').filter(has=page.locator('input[name="kind"][value="favorite"]'))
                form.locator('input[name="title"]').fill('Личный маркер '+uid)
                form.locator('textarea').fill('Секрет '+uid)
                form.get_by_role('button',name='Сохранить').click()
                page.get_by_text('Изменения сохранены',exact=True).wait_for()
                favorite_summary=page.get_by_text('Избранное · Личный маркер '+uid,exact=True)
                favorite_summary.click()
                favorite=page.locator('details').filter(has=favorite_summary)
                assert favorite.get_by_role('link',name='Материал кабинета '+uid,exact=True).is_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                page.screenshot(path=str(out/f'a10-{role}-workspace-{width}.png'),full_page=True)
                if role=='researcher':
                    with app.test_request_context('/'):
                        admin_path=url_for('admin.dashboard')
                    assert page.locator(f'a[href="{admin_path}"]').count()==0
                    assert page.locator('[data-researcher-role]').is_visible()
                    assert page.locator('meta[name="research-suggestions-url"]').count()==0
                    denied=page.request.get(urljoin(origin,admin_path));assert denied.status==403
                # Submit exact evidence from the public article with the real source picker.
                page.goto(urljoin(origin,article_path));page.get_by_role('link',name='Сохранить в кабинет или предложить дополнение').click()
                page.locator('#workspace-source-query').fill('Синтетический источник '+uid)
                page.get_by_role('button',name='Найти',exact=True).click()
                page.locator('[data-source-results]').locator(f'option[value="{source_id}"]').wait_for(state='attached')
                page.locator('[data-source-results]').select_option(str(source_id))
                correction=page.locator('form').filter(has=page.locator('input[name="action"][value="submit_correction"]'))
                for name,value in [('locator','Л. 1'),('fragment','Тестовый материал'),('quote','Подтверждающая цитата'),('proposed_text','Уточнение '+uid)]:correction.locator(f'[name="{name}"]').fill(value)
                correction.get_by_role('button',name='Отправить редактору').click()
                page.get_by_text('Изменения сохранены',exact=True).wait_for()
                page.get_by_text('ожидает рассмотрения',exact=False).wait_for()
                with SessionFactory() as db:
                    stored=db.query(ResearchSuggestion).filter_by(article_id=article_id,suggestion_type='correction').one();assert stored.status=='pending'
                ctx2=browser.new_context(viewport={'width':width,'height':920});ctx2.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin) else route.abort())
                otherpage=ctx2.new_page();otherpage.goto(urljoin(origin,login_path));otherpage.locator('input[name="username_or_email"]').fill(othername);otherpage.locator('input[name="password"]').fill(password)
                with otherpage.expect_navigation():otherpage.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                otherpage.goto(urljoin(origin,workspace_path));assert 'Личный маркер '+uid not in otherpage.content();assert otherpage.locator('#workspace-recommendations').count()==0;ctx2.close()
            finally:ctx.close();browser.close()
    print(f'A10 {role} workspace Chromium390/Firefox1440 PASS')
