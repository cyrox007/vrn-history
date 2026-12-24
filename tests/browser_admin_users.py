"""Новые штатные административные формы, настоящий loopback Flask/PG/Redis."""
import json
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from playwright.sync_api import sync_playwright

from components.models.user import User
from components.models import Article, Category, UserActivity
from database import SessionFactory


def check_admin_users(app, origin, out):
    with app.test_request_context("/"):
        login_path = url_for("auth.login")
        list_path = url_for("admin.users_list")
        create_path = url_for("admin.user_create")
        password_path = url_for("auth.change_password")
        activity_path = url_for("admin.activity_list")
    results = []
    with sync_playwright() as playwright:
        for engine, width in ((playwright.chromium, 390), (playwright.firefox, 1440)):
            nonce = uuid4().hex[:8]
            admin_login = "u02-admin-" + nonce
            user_login = "u02-editor-" + nonce
            renamed = "u02-renamed-" + nonce
            password = "fixture-user-password"
            with SessionFactory() as db:
                admin = User.create_user(db, admin_login, f"{admin_login}@example.test",
                                         password, role="admin")
                admin_id = admin.id
                db.commit()
            browser = engine.launch(headless=True)
            ctx = browser.new_context(viewport={"width": width, "height": 900})
            page = ctx.new_page()
            try:
                page.goto(urljoin(origin, login_path))
                page.locator('input[name="username_or_email"]').fill(admin_login)
                page.locator('input[name="password"]').fill(password)
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.goto(urljoin(origin, list_path))
                page.get_by_role("link", name="Создать пользователя").click()
                page.wait_for_url("**" + create_path)
                assert page.get_by_role("heading", name="Создать пользователя").is_visible()
                data = {"username":user_login, "email":f"{user_login}@example.com",
                        "firstname":"Синтетическое", "surname":"Имя",
                        "password":password,"confirm_password":password}
                for key, value in data.items():
                    page.locator(f'input[name="{key}"]').fill(value)
                page.locator('select[name="role"]').select_option("editor")
                page.screenshot(path=str(out / f"u02-create-{width}.png"))
                # Скриншот до отправки содержит только синтетические данные;
                # password widget скрывает содержимое.
                with page.expect_navigation():
                    page.locator('form[action$="/users/create"] input[type="submit"]').click()
                assert page.get_by_role("heading", name="Редактирование пользователя").is_visible()
                with SessionFactory() as db:
                    user = User.get_by_username_or_email(db,user_login)
                    assert user and user.role=="editor" and user.check_password(password) and user.must_change_password
                    user_id, old_hash = user.id, user.hash_password
                # Первый вход с временным паролем требует штатной смены пароля.
                editor_ctx = browser.new_context(viewport={"width":width,"height":900})
                try:
                    editor = editor_ctx.new_page()
                    editor.goto(urljoin(origin,login_path))
                    editor.locator('input[name="username_or_email"]').fill(user_login)
                    editor.locator('input[name="password"]').fill(password)
                    editor.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                    editor.wait_for_url("**" + password_path)
                    assert editor.get_by_role("heading",name="Смена пароля").is_visible()
                    editor.screenshot(path=str(out / f"u03-required-password-{width}.png"))
                    for key,value in {"current_password":password,"password":"fixture-own-new-password",
                                      "confirm_password":"fixture-own-new-password"}.items():
                        editor.locator(f'input[name="{key}"]').fill(value)
                    with editor.expect_navigation():
                        editor.locator('form.auth-form input[type="submit"]').click()
                    with SessionFactory() as db:
                        user=db.get(User,user_id)
                        assert not user.must_change_password and user.check_password("fixture-own-new-password")
                        old_hash=user.hash_password
                    editor.goto(urljoin(origin,create_path))
                    assert editor.url != urljoin(origin,create_path)
                    assert editor.get_by_role("heading",name="Создать пользователя").count()==0
                    # Штатная навигация редактора: собственные статьи,
                    # общий раздел доступен для выбора, не для изменения.
                    with SessionFactory() as db:
                        category = Category(name="U014 "+nonce, slug="u014-"+nonce)
                        db.add(category); db.flush()
                        db.add_all([
                            Article(title="Собственная U014 "+nonce, slug="u014-own-"+nonce,
                                    status="draft", content="<p>Материал</p>", author_id=user_id,
                                    category_id=category.id),
                            Article(title="Другая U014 "+nonce, slug="u014-other-"+nonce,
                                    status="draft", content="<p>Материал</p>", author_id=admin_id,
                                    category_id=category.id),
                        ])
                        category_id=category.id
                        db.commit()
                    with app.test_request_context("/"):
                        catalog_path=url_for("admin.articles_list",category_id=category_id)
                    editor.goto(urljoin(origin,catalog_path))
                    assert editor.get_by_text("Собственная U014 "+nonce,exact=True).is_visible()
                    assert editor.get_by_text("Другая U014 "+nonce,exact=True).count()==0
                    assert editor.get_by_role("link",name="Настроить текущий раздел",exact=False).count()==0
                    editor.screenshot(path=str(out / f"u014-catalog-{width}.png"))
                finally:
                    editor_ctx.close()
                # Блокируем и разблокируем из карточки без удаления записи.
                with page.expect_navigation():
                    page.get_by_role("button", name="Заблокировать", exact=True).click()
                assert page.get_by_text("Заблокирован", exact=True).is_visible()
                page.screenshot(path=str(out / f"u03-blocked-{width}.png"))
                with SessionFactory() as db:
                    assert db.get(User,user_id).is_blocked
                with page.expect_navigation():
                    page.get_by_role("button", name="Разблокировать", exact=True).click()
                with SessionFactory() as db:
                    assert not db.get(User,user_id).is_blocked
                page.locator('input[name="account-username"]').fill(renamed)
                page.locator('input[name="account-email"]').fill(f"{renamed}@example.com")
                page.locator('select[name="account-role"]').select_option("admin")
                with page.expect_navigation():
                    page.locator('form[action$="/account"] input[type="submit"]').click()
                with SessionFactory() as db:
                    user=db.get(User,user_id)
                    assert (user.username,user.role,user.hash_password)==(renamed,"admin",old_hash)
                page.goto(urljoin(origin,list_path))
                page.locator('input[name="q"]').fill(renamed)
                page.locator('select[name="role"]').select_option("admin")
                with page.expect_navigation():
                    page.get_by_role("button", name="Найти").click()
                assert page.get_by_text(renamed,exact=True).is_visible()
                assert page.locator(".user-list__table tbody tr").count()==1
                # Сохраняем фактические размеры и скриншот до проверки:
                # при сбое видно, какой элемент выходит за пределы документа.
                layout = page.evaluate("""() => {
                    const root = document.documentElement;
                    const viewport = root.clientWidth;
                    const overflow = [...document.querySelectorAll('body *')].map(el => {
                        const rect = el.getBoundingClientRect();
                        const clip = [];
                        for (let p = el.parentElement; p && p !== root; p = p.parentElement) {
                            if (['auto', 'scroll', 'hidden', 'clip'].includes(getComputedStyle(p).overflowX)) {
                                clip.push({tag:p.tagName, cls:String(p.className), width:p.clientWidth});
                            }
                        }
                        return {tag:el.tagName, cls:String(el.className), id:el.id, left:rect.left,
                                right:rect.right, width:rect.width, scroll:el.scrollWidth, clip};
                    }).filter(x => x.left < -1 || x.right > viewport+1);
                    return {viewport, scroll:root.scrollWidth,
                            overflow:overflow.sort((a,b) => a.clip.length - b.clip.length ||
                                                        b.right - a.right).slice(0,40)};
                }""")
                print("U01.2 filter layout:", engine.name, width, json.dumps(layout, ensure_ascii=False), flush=True)
                page.screenshot(path=str(out / f"u02-filter-{width}.png"))
                assert layout["scroll"] <= layout["viewport"] + 1, layout
                if width <= 390:
                    wrap = page.locator(".user-list .admin-table-wrap")
                    dimensions = wrap.evaluate("""el => {
                        const before = el.scrollLeft;
                        el.scrollLeft = el.scrollWidth;
                        const after = el.scrollLeft;
                        el.scrollLeft = before;
                        return {width: el.clientWidth, scroll: el.scrollWidth, moved: after > before};
                    }""")
                    assert dimensions["scroll"] > dimensions["width"] and dimensions["moved"], dimensions
                    assert wrap.get_by_role("columnheader", name="Действия", exact=True).count() == 1
                with SessionFactory() as db:
                    rows = db.query(UserActivity).filter_by(entity_type="user", entity_id=user_id).all()
                    actions = [row.action for row in rows]
                    assert actions.count("user.create") == 1, actions
                    assert actions.count("user.role") == 1, actions
                    assert actions.count("user.block") == 1, actions
                    assert actions.count("user.unblock") == 1, actions
                    assert actions.count("user.sessions.revoke") == 4, actions
                page.goto(urljoin(origin, activity_path) + f"?user_id={admin_id}&action=user.role&entity_type=user")
                assert page.locator(".activity-table code").filter(has_text="Изменение роли").is_visible()
                page.screenshot(path=str(out / f"u05-activity-{width}.png"))
                results.append({"engine":engine.name,"width":width,"create":True,"editor_denied":True,
                                "edit":True,"filter":True,"password_unchanged":True,"forced_password":True,"block_unblock":True,"u014_editor_catalog":True,"u015_audit":True})
            finally:
                ctx.close()
                browser.close()
    print("U01.2 admin users browser:", json.dumps(results, ensure_ascii=False), flush=True)
