"""Actual public and authenticated editor/reader workflows. No external send."""
from datetime import datetime,timedelta
from pathlib import Path
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright
from components.models import Article,ArticleProfile,HistoricalEntity,ResearchWorkspaceItem,User
from services.telegram_thematic import confirm_link_from_verified_adapter
from database import SessionFactory

def check_remaining_workflows(app,origin,out):
    old={key:app.config.get(key) for key in ("ARTICLE_COMMENTS_ENABLED","THEMATIC_TELEGRAM_ENABLED")}
    app.config.update(ARTICLE_COMMENTS_ENABLED=True,THEMATIC_TELEGRAM_ENABLED=True)
    try:
        with sync_playwright() as pw:
            for engine,width in ((pw.chromium,390),(pw.firefox,1440)):
                uid=uuid4().hex[:8];password="synthetic-local-password"
                with SessionFactory() as db:
                    admin=User.create_user(db,"a17-admin-"+uid,"a17-admin-"+uid+"@example.test",password,role="admin")
                    reader=User.create_user(db,"a17-reader-"+uid,"a17-reader-"+uid+"@example.test",password,role="researcher")
                    slug="discussion-"+uid;reader_name=reader.username;admin_name=admin.username
                    article=Article(title="Учебная статья "+uid,slug=slug,status="published",content="<p>Синтетический текст.</p>",author_id=admin.id)
                    entity=HistoricalEntity(kind="person",canonical_name="Учебная персона "+uid,slug="person-"+uid,primary_article=article)
                    article.profile=ArticleProfile(entity=entity,kind="person")
                    db.add(article);db.flush();aid=article.id
                    db.add(ResearchWorkspaceItem(owner_id=reader.id,kind="subscription",title="Учебная тема",text="",filters={"q":"Учебная","kind":"person"},created_at=datetime.utcnow()-timedelta(days=1)));db.commit()
                with app.test_request_context("/"):
                    login=url_for("auth.login")
                    public_path=url_for("public.article_detail",article_slug=slug)
                    moderation=url_for("admin.article_comments",article_id=aid)
                    workspace=url_for("researcher.workspace")
                browser=engine.launch(headless=True)
                def context():
                    ctx=browser.new_context(viewport={"width":width,"height":920},has_touch=width==390)
                    ctx.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
                    return ctx
                reader_context=context();admin_context=context();public_context=context()
                def log_in(ctx,username):
                    page=ctx.new_page();page.goto(origin+login,wait_until="domcontentloaded")
                    page.locator('input[name="username_or_email"]').fill(username);page.locator('input[name="password"]').fill(password)
                    with page.expect_navigation():page.locator("form").locator('input[type="submit"],button[type="submit"]').first.click()
                    return page
                try:
                    page=log_in(reader_context,reader_name)
                    page.goto(origin+public_path,wait_until="domcontentloaded")
                    page.get_by_role("link",name="Предложить комментарий в кабинете").click()
                    page.get_by_text("Предложить комментарий",exact=True).click()
                    page.locator('input[name="display_name"]').fill("Учебный читатель")
                    page.locator('textarea[name="body"]').fill("Учебный комментарий "+uid+" <b>текст</b>")
                    page.get_by_role("button",name="На модерацию").click()
                    page.get_by_text("Учебный читатель · Ожидает модерации",exact=False).wait_for()
                    page.get_by_role("heading",name="По вашим темам").wait_for()
                    assert page.get_by_role("link",name="Учебная статья "+uid).count()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                    page.locator("#workspace-message").scroll_into_view_if_needed()
                    page.screenshot(path=str(out/f"a17-owner-{width}.png"),full_page=True)
                    public=public_context.new_page();public.goto(origin+public_path)
                    assert not public.get_by_text("Учебный комментарий "+uid,exact=False).count()
                    admin=log_in(admin_context,admin_name)
                    admin.goto(origin+moderation,wait_until="domcontentloaded")
                    admin.get_by_text("Учебный комментарий "+uid,exact=False).wait_for()
                    admin.get_by_role("button",name="Одобрить текущую редакцию").click()
                    admin.get_by_role("button",name="Отозвать").wait_for()
                    admin.screenshot(path=str(out/f"a17-moderator-{width}.png"),full_page=True)
                    public.reload();comment=public.get_by_text("Учебный комментарий "+uid+" <b>текст</b>",exact=True);comment.wait_for()
                    assert public.locator(".article-discussion b").count()==0
                    comment.scroll_into_view_if_needed();public.screenshot(path=str(out/f"a17-public-{width}.png"),full_page=True)
                    admin.get_by_role("button",name="Отозвать").click();admin.get_by_text("отозван",exact=False).first.wait_for()
                    public.reload();assert not public.get_by_text("Учебный комментарий "+uid,exact=False).count()
                    page.goto(origin+workspace)
                    page.get_by_role("button",name="Код привязки (тестовый контур)").click()
                    message=page.locator("#workspace-message");message.get_by_text("Одноразовый код привязки",exact=False).wait_for()
                    code=message.inner_text().split(": ")[-1]
                    with SessionFactory() as db:confirm_link_from_verified_adapter(db,code,uuid4().hex*2);db.commit()
                    page.reload();page.get_by_role("button",name="Разрешить Telegram").click()
                    page.get_by_role("button",name="Отписаться от Telegram").wait_for()
                    page.get_by_text("Реальные сообщения не отправляются.",exact=False).scroll_into_view_if_needed()
                    page.screenshot(path=str(out/f"a16-telegram-{width}.png"),full_page=True)
                    page.get_by_role("button",name="Отписаться от Telegram").click()
                    page.get_by_role("button",name="Разрешить Telegram").wait_for()
                    page.get_by_role("button",name="Отменить привязку Telegram").click()
                    page.get_by_role("button",name="Код привязки (тестовый контур)").wait_for()
                    print(f"A16/A17 {engine.name} {width} PASS: private submission, explicit approval, escape, public revoke, recommendations, synthetic verified binding, opt-in and unsubscribe",flush=True)
                finally:
                    reader_context.close();admin_context.close();public_context.close();browser.close()
    finally:app.config.update(old)
