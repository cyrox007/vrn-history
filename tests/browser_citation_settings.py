"""Проверка оформления и штатных действий редактора шаблона цитирования."""
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import func, select

from components.models import CitationTemplateVersion, User
from database import SessionFactory
from services.citation_templates import DEFAULT_NAME, FIELDS, NEW_VERSION_NAME, active_version


def _version_state():
    with SessionFactory() as db:
        current = active_version(db)
        return (db.scalar(select(func.count()).select_from(CitationTemplateVersion)),
                current.id if current else 0, current.pattern if current else None,
                current.name if current else DEFAULT_NAME)


def _no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), page.url
    assert page.locator("#citation-help").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    assert page.locator(".citation-settings__fields").evaluate(
        "node => [...node.children].every(item => item.scrollWidth <= item.clientWidth + 1)")


def check_citation_settings(app, origin, out, *, chromium_only=False):
    with app.test_request_context("/"):
        login_path = url_for("auth.login")
        settings_path = url_for("admin.citation_settings")
    settings_url = urljoin(origin, settings_path)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        desktop = playwright.chromium if chromium_only else playwright.firefox
        for engine, width in ((playwright.chromium, 390), (desktop, 1440)):
            admin_login = "citation-ui-" + uuid4().hex[:8]
            password = "fixture-citation-ui-password"
            with SessionFactory() as db:
                User.create_user(db, admin_login, f"{admin_login}@example.test", password, role="admin")
                db.commit()
            browser = engine.launch(headless=True)
            context = browser.new_context(viewport={"width": width, "height": 900})
            page = context.new_page()
            try:
                page.goto(urljoin(origin, login_path))
                page.locator('input[name="username_or_email"]').fill(admin_login)
                page.locator('input[name="password"]').fill(password)
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.goto(settings_url)
                expect(page.get_by_role("heading", name="Цитирование", exact=True)).to_be_visible()
                before = _version_state()
                expect(page.locator('#citation-editor input[name="name"]')).to_have_count(0)
                help_box = page.locator("#citation-help")
                summary = help_box.locator("summary")
                fields = help_box.locator(".citation-settings__fields")
                expect(fields).not_to_be_visible()
                summary.focus()
                summary.press("Space")
                expect(fields).to_be_visible()
                assert help_box.evaluate("node => node.open")
                rows = fields.locator(".citation-settings__field")
                expect(rows).to_have_count(len(FIELDS))
                assert [(row.locator("dt code").inner_text(), row.locator("dd").inner_text())
                        for row in rows.all()] == [("{" + key + "}", value) for key, value in FIELDS.items()]
                columns = fields.evaluate("node => getComputedStyle(node).gridTemplateColumns.split(' ').length")
                assert (columns == 1 if width == 390 else columns >= 2), (width, columns)
                _no_overflow(page)
                assert fields.locator("code").evaluate_all(
                    "nodes => nodes.every(node => node.getClientRects().length === 1)")
                # Показываем всю карточку на мобильном, без перекрытия приклеенным меню.
                summary.evaluate("node => node.blur()")
                card = page.locator(".citation-settings > .admin-card").first
                card_height = card.evaluate("node => Math.ceil(node.getBoundingClientRect().height)")
                page.set_viewport_size({"width": width, "height": max(900, card_height + 240)})
                card.screenshot(path=str(out / f"citation-template-{width}.png"))
                page.set_viewport_size({"width": width, "height": 900})
                summary.click()
                expect(fields).not_to_be_visible()
                # AJAX-предпросмотр не создаёт версии, ручной submit показывает тот же результат.
                pattern = "ПРОВЕРКА ШАБЛОНА: {title}[[. {published_on}]] — {url}"
                with page.expect_response(lambda response: response.url == settings_url
                                          and response.request.method == "POST") as result:
                    page.locator("#citation-pattern").fill(pattern)
                assert result.value.ok, result.value.status
                expect(page.locator("#citation-preview-title")).to_have_text("Предпросмотр изменений")
                expect(page.locator("[data-citation-preview]").first).to_contain_text("ПРОВЕРКА ШАБЛОНА:")
                assert _version_state() == before
                with page.expect_navigation():
                    page.get_by_role("button", name="Предпросмотр", exact=True).click()
                expect(page.locator("#citation-preview-title")).to_have_text("Предпросмотр изменений")
                expect(page.locator("#citation-pattern")).to_have_value(pattern)
                expect(page.locator("[data-citation-preview]").first).to_contain_text("ПРОВЕРКА ШАБЛОНА:")
                assert _version_state() == before
                with page.expect_navigation():
                    page.get_by_role("button", name="Опубликовать версию", exact=True).click()
                expect(page.locator(".citation-settings__status")).to_contain_text(NEW_VERSION_NAME)
                after = _version_state()
                assert after[0] == before[0] + 1 and after[2:] == (pattern, NEW_VERSION_NAME)
                # Возвращаем прежний формат штатным восстановлением, без удаления истории.
                restore_value = str(before[1])
                restore_form = page.locator(f'form:has(input[name="restored_from"][value="{restore_value}"])').first
                if not restore_form.is_visible():
                    restore_form.locator("xpath=ancestor::details[1]/summary").click()
                with page.expect_navigation():
                    restore_form.get_by_role("button", name="Восстановить", exact=False).click()
                restored = _version_state()
                assert restored[0] == before[0] + 2 and restored[2:] == before[2:]
                print(f"citation-settings {engine.name} {width}px: fields={len(FIELDS)}, columns={columns}, "
                      "details, keyboard, preview/publish/restore, no overflow PASS", flush=True)
            finally:
                context.close()
                browser.close()
