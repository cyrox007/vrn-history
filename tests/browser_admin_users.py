"""Новые штатные административные формы, настоящий loopback Flask/PG/Redis."""
import json
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from playwright.sync_api import sync_playwright, expect

from components.models.user import User
from components.models import Article, Category, HistoricalEntity, UserActivity
from database import SessionFactory
from browser_admin_fields import assert_admin_fields


def check_admin_users(app, origin, out, *, profiles=(("chromium", 390), ("firefox", 1440))):
    with app.test_request_context("/"):
        login_path = url_for("auth.login")
        list_path = url_for("admin.users_list")
        create_path = url_for("admin.user_create")
        password_path = url_for("auth.change_password")
        activity_path = url_for("admin.activity_list")
        category_path = url_for("admin.categories_create")
        map_path = url_for("admin.historical_map")
    results = []
    with sync_playwright() as playwright:
        for engine_name, width in profiles:
            engine = getattr(playwright, engine_name)
            nonce = uuid4().hex[:8]
            admin_login = "u02-admin-" + nonce
            user_login = "u02-editor-" + nonce
            renamed = "u02-renamed-" + nonce
            password = "fixture-user-password"
            with SessionFactory() as db:
                admin = User.create_user(db, admin_login, f"{admin_login}@example.com",
                                         password, role="admin")
                admin_id = admin.id
                db.add(HistoricalEntity(kind="place",canonical_name="Лабораторное место "+nonce,slug="base-field-place-"+nonce))
                db.commit()
            browser = engine.launch(headless=True)
            ctx = browser.new_context(viewport={"width": width, "height": 900})
            page = ctx.new_page()
            try:
                page.goto(urljoin(origin, login_path))
                assert_admin_fields(page.locator("form.auth-form"))
                page.locator('input[name="username_or_email"]').fill(admin_login)
                page.locator('input[name="password"]').fill(password)
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.goto(urljoin(origin, list_path))
                assert_admin_fields(page.locator(".user-list"))
                page.get_by_role("link", name="Создать пользователя").click()
                page.wait_for_url("**" + create_path)
                assert page.get_by_role("heading", name="Создать пользователя").is_visible()
                assert_admin_fields(page.locator("form[action$='/users/create']"))
                assert page.locator("fieldset.user-edit__section").count() == 3
                assert page.locator('input[name="username"]').evaluate("el => el.required")
                assert not page.locator('input[name="middlename"]').evaluate("el => el.required")
                page.locator('input[name="username"]').evaluate("el => el.reportValidity()")
                expect(page.locator('#username-feedback')).to_have_text("Заполните обязательное поле.")
                assert page.locator('input[name="username"]').get_attribute("aria-invalid") == "true"
                password_input = page.locator('input[name="password"]')
                strength = page.locator('[data-password-strength]')
                bar = page.locator('[data-password-strength-bar]')
                strength_text = page.locator('[data-password-strength-text]')
                expect(strength).to_be_hidden()
                assert bar.evaluate("el => el.value") == 0
                manual_values = ("short", "aaaaaaaa", "Abcdef1234", "LongManualFixture9_123")
                leaked_requests = []
                def observe_request(req):
                    # Только синтетические маркеры ручного ввода. Не журналируем
                    # тело запроса даже при сбое проверки.
                    if any(value in req.url or value in (req.post_data or "") for value in manual_values):
                        leaked_requests.append(True)
                page.on("request", observe_request)
                for value, level, title in (
                    (manual_values[0], 1, "Недостаточная длина"),
                    (manual_values[1], 2, "Низкая"),
                    (manual_values[2], 3, "Средняя"),
                    (manual_values[3], 4, "Выше базовой"),
                ):
                    password_input.fill(value)
                    expect(strength).to_be_visible()
                    expect(strength).to_have_attribute("data-strength-level", str(level))
                    assert bar.evaluate("el => el.value") == level
                    expect(strength_text).to_contain_text(title)
                password_input.fill("")
                expect(strength).to_be_hidden()
                assert bar.evaluate("el => el.value") == 0
                generate = page.get_by_role("button", name="Сгенерировать пароль")
                show = page.locator('[data-password-show]')
                expect(page.get_by_role("button", name="Показать пароль")).to_be_visible()
                expect(generate).to_have_attribute("title", "Сгенерировать пароль")
                expect(show).to_have_attribute("title", "Показать пароль")
                expect(generate).to_have_attribute("type", "button")
                expect(show).to_have_attribute("type", "button")
                expect(show.locator("[data-eye-open]")).to_be_visible()
                expect(show.locator("[data-eye-closed]")).to_be_hidden()
                geometry = password_input.evaluate("""el => {
                    const field = el.getBoundingClientRect();
                    const buttons = [...el.parentElement.querySelectorAll('button')];
                    const tools = el.parentElement.querySelector('.user-edit__password-tools').getBoundingClientRect();
                    return {inside: tools.right <= field.right && tools.left >= field.left &&
                                      tools.top >= field.top && tools.bottom <= field.bottom,
                            padding: parseFloat(getComputedStyle(el).paddingInlineEnd),
                            toolsWidth: tools.width,
                            minTouch: Math.min(...buttons.map(b => Math.min(b.offsetWidth, b.offsetHeight)))};
                }""")
                assert geometry["inside"] and geometry["padding"] >= geometry["toolsWidth"] + 4, geometry
                assert geometry["minTouch"] >= 32, geometry
                # Tab и Enter активируют генератор без отправки формы.
                password_input.focus()
                password_input.press("Tab")
                expect(generate).to_be_focused()
                assert generate.evaluate("el => getComputedStyle(el, '::after').content") != "none"
                generate.press("Enter")
                expect(strength).to_be_hidden()
                assert not leaked_requests, "Оценка пароля не должна отправлять синтетические значения."
                generated = password_input.input_value()
                assert len(generated) == 10 and all(c.isascii() and (c.isalnum() or c in "-_") for c in generated)
                assert page.locator('input[name="confirm_password"]').input_value() == generated
                assert page.locator('input[name="password"]').get_attribute("type") == "password"
                generate.press("Tab")
                expect(show).to_be_focused()
                show.press("Enter")
                assert password_input.get_attribute("type") == "text"
                assert page.locator('input[name="confirm_password"]').get_attribute("type") == "text"
                expect(show).to_have_attribute("title", "Скрыть пароль")
                expect(page.get_by_role("button", name="Скрыть пароль")).to_be_visible()
                expect(show.locator("[data-eye-open]")).to_be_hidden()
                expect(show.locator("[data-eye-closed]")).to_be_visible()
                show.press("Enter")
                assert password_input.get_attribute("type") == "password"
                expect(show).to_have_attribute("title", "Показать пароль")
                expect(page.get_by_role("button", name="Показать пароль")).to_be_visible()
                password_input.fill(manual_values[3])
                expect(strength).to_be_visible()
                expect(strength_text).to_contain_text("Выше базовой")
                assert not leaked_requests
                page.locator('input[name="confirm_password"]').fill("different-password")
                expect(page.locator('#confirm_password-feedback')).to_have_text("Пароли должны совпадать")
                expect(page.locator('[data-password-status]')).to_have_text("")
                assert page.get_by_role("switch", name="Монашество", exact=False).is_visible()
                page.locator('input[name="is_monk"]').check()
                rank = page.locator('select[name="church_rank"]')
                assert rank.evaluate("el => el.required")
                assert rank.locator('option[value="priest"]').count() == 0
                rank.select_option("hieromonk")
                page.locator('input[name="is_monk"]').uncheck()
                assert not rank.evaluate("el => el.required")
                assert rank.locator('option[value="hieromonk"]').count() == 0
                rank.select_option("priest")
                username = page.locator('input[name="username"]')
                username.fill(admin_login)
                expect(page.locator('#username-feedback')).to_have_text("Уже занято")
                username.fill(user_login)
                expect(page.locator('#username-feedback')).to_have_text("Свободно")
                # Проверяем задержанный ответ без зависимости от тайминга сети:
                # фактический HTTP первой проверки уже завершён, возвращаем
                # её JSON клиентскому коду после более свежего ответа.
                page.evaluate("""oldValue => {
                    const original = window.fetch;
                    window.fetch = async (...args) => {
                        const response = await original(...args);
                        if (String(args[0]).endsWith('/check-identity') &&
                            JSON.parse(args[1].body).value === oldValue) {
                            await new Promise(resolve => setTimeout(resolve, 1200));
                        }
                        return response;
                    };
                }""", admin_login)
                with page.expect_response(lambda response: response.url.endswith('/check-identity')):
                    username.fill(admin_login)
                username.fill(user_login)
                expect(page.locator('#username-feedback')).to_have_text("Свободно")
                page.wait_for_timeout(1250)
                assert page.locator('#username-feedback').inner_text() == "Свободно"
                page.route("**/check-identity", lambda route: route.abort())
                page.locator('input[name="email"]').fill(f"{user_login}@example.com")
                expect(page.locator('#email-feedback')).to_contain_text("Не удалось проверить.")
                page.unroute("**/check-identity")
                page.locator('input[name="email"]').fill(f"{admin_login}@example.com")
                # Адрес администратора занят в отдельной записи.
                expect(page.locator('#email-feedback')).to_have_text("Уже занято")
                page.locator('input[name="email"]').fill(f"{user_login}@example.com")
                expect(page.locator('#email-feedback')).to_have_text("Свободно")
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
                data = {"username":user_login, "email":f"{user_login}@example.com",
                        "firstname":"Синтетическое", "surname":"Имя",
                        "password":password,"confirm_password":password}
                for key, value in data.items():
                    page.locator(f'input[name="{key}"]').fill(value)
                page.locator('select[name="role"]').select_option("editor")
                for name in ("firstname", "surname", "password", "confirm_password"):
                    assert page.locator(f'input[name="{name}"]').evaluate("el => el.validity.valid")
                    expect(page.locator(f'input[name="{name}"]')).not_to_have_attribute("aria-invalid", "true")
                expect(page.locator('[data-password-status]')).to_have_text("")
                expect(strength).to_be_visible()
                page.evaluate("document.querySelector('.admin-content').scrollTo(0,0); window.scrollTo(0,0)")
                # Полная форма в артефакте и проверка валидных заполненных полей.
                page.screenshot(path=str(out / f"u02-create-{width}.png"), full_page=True, animations="disabled")
                # Скриншот до отправки содержит только синтетические данные;
                # password widget скрывает содержимое.
                with page.expect_navigation():
                    page.locator('form[action$="/users/create"] input[type="submit"]').click()
                assert page.get_by_role("heading", name="Редактирование пользователя").is_visible()
                with SessionFactory() as db:
                    user = User.get_by_username_or_email(db,user_login)
                    assert user and user.role=="editor" and user.check_password(password) and user.must_change_password
                    assert user.user_data["church_rank"] == "priest" and not user.user_data["is_monk"]
                    assert user.role == "editor" and "role" not in user.user_data
                    user_id, old_hash = user.id, user.hash_password
                    avatar_url = user.user_data["avatar"]
                image = page.locator("[data-avatar-image]")
                expect(image).to_be_visible()
                assert image.evaluate("e => e.complete && e.naturalWidth > 0")
                # Реальная отсутствующая картинка: fallback не меняет профиль.
                missing = f"/static/uploads/us_avatars/fixture-missing-{nonce}.webp"
                with SessionFactory() as db:
                    user = db.get(User, user_id)
                    user.user_data = {**user.user_data, "avatar": missing}
                    db.commit()
                with page.expect_response(lambda r:r.url.endswith(missing) and r.status==404):
                    page.reload()
                expect(image).to_be_hidden()
                expect(page.locator("[data-avatar-initials]")).to_be_visible()
                assert page.locator("[data-avatar-initials]").inner_text().strip()
                page.locator(".user-edit__identity").screenshot(path=str(out / f"u01-avatar-fallback-{width}.png"))
                with SessionFactory() as db:
                    user = db.get(User, user_id)
                    assert user.user_data["avatar"] == missing
                    user.user_data = {**user.user_data, "avatar": avatar_url}
                    db.commit()
                page.reload()
                expect(image).to_be_visible()
                # Текущее значение редактируемого аккаунта свободно для него.
                page.locator('input[name="account-username"]').fill(user_login)
                page.locator('input[name="account-username"]').press("Tab")
                expect(page.locator('#account-username-feedback')).to_have_text("Свободно")
                page.locator('input[name="account-email"]').fill(f"{user_login}@example.com")
                page.locator('input[name="account-email"]').press("Tab")
                expect(page.locator('#account-email-feedback')).to_have_text("Свободно")
                page.get_by_role("button", name="Сгенерировать пароль").click()
                assert len(page.locator('input[name="password"]').input_value()) == 10
                assert page.locator('input[name="password"]').get_attribute("type") == "password"
                page.locator('input[name="password"]').fill("")
                page.locator('input[name="confirm_password"]').fill("")
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
                page.evaluate("document.querySelector('.admin-content').scrollTo(0,0); window.scrollTo(0,0)")
                page.screenshot(path=str(out / f"u01-user-form-edit-{width}.png"), full_page=True, animations="disabled")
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
                    assert "role" not in user.user_data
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
                assert_admin_fields(page.locator("form.activity-filters"))
                page.screenshot(path=str(out / f"u05-activity-{width}.png"))
                assert page.goto(urljoin(origin, category_path)).ok
                assert_admin_fields(page.locator("#category-form"))
                assert page.goto(urljoin(origin, map_path)).ok
                assert_admin_fields(page.locator(".admin-card").filter(has_text="Лабораторное место "+nonce))
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                print(f"admin-base-fields {engine.name} {width}px: login, users, activity, category, historical map PASS",flush=True)
                results.append({"engine":engine.name,"width":width,"create":True,"editor_denied":True,
                                "edit":True,"filter":True,"password_unchanged":True,"forced_password":True,"block_unblock":True,"u014_editor_catalog":True,"u015_audit":True,"u01_user_form":True,"u01_password_icons_strength":True,"u016_role_column":True})
            finally:
                ctx.close()
                browser.close()
    print("U01.2 admin users browser:", json.dumps(results, ensure_ascii=False), flush=True)
