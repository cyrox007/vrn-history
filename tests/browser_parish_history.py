"""Редактор добавляет свидетельство; читатель выбирает год на карточке храма."""
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright, expect
from components.models import Article, User, HistoricalAssertion
from database import SessionFactory
from test_parish_history import seed


def check_parish_history(app,origin,out,quill_dir=None):
    nonce=uuid4().hex[:12]
    with SessionFactory() as db:
        actor=User.create_user(db,"parish-browser-"+nonce,nonce+"@example.test","synthetic-browser-password",role="editor")
        article=Article(title="Приходской браузерный пример",slug="parish-browser-"+nonce,status="published",
                        content="<p>Текст не меняется.</p>",author=actor)
        db.add(article);db.flush();ids=seed(db,actor,article);db.commit()
    with app.test_request_context("/"):
        login=url_for("auth.login")
        edit=url_for("admin.articles_edit",article_id=ids['article'])
        public=url_for("public.church_detail",entity_slug=ids['slug'])
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":1280,"height":900})
            if quill_dir is not None:
                # Локальный прогон допускает точные ранее скачанные файлы CDN той же версии.
                for name in ("quill.min.js","quill.snow.css"):
                    page.route("https://cdn.jsdelivr.net/npm/quill@2.0.3/dist/"+name,
                        lambda route, _request, path=quill_dir/name: route.fulfill(path=path))
            page.goto(origin+login)
            page.locator('input[name="username_or_email"]').fill(ids['username'])
            page.locator('input[name="password"]').fill("synthetic-browser-password")
            with page.expect_navigation():
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
            assert page.goto(origin+edit).ok
            page.get_by_role('tab',name='Исторические данные').click()
            box=page.locator('.history-form').filter(has=page.get_by_role('heading',name='Исторические утверждения',exact=True)).first
            box.get_by_text('Новая группа утверждений',exact=True).click()
            box.get_by_label('Тип',exact=True).select_option('parish_history')
            box.get_by_label('Название факта').fill('Служение учебного настоятеля')
            box.get_by_role('button',name='Создать группу',exact=True).click()
            group=box.locator('details[data-group-key]').filter(has=page.get_by_text('Служение учебного настоятеля',exact=True))
            expect(group).to_be_visible(timeout=20000)
            group.locator('summary').first.click()
            group.get_by_text('Добавить вариант',exact=True).first.click()
            group.get_by_label('Вид приходского свидетельства').select_option('parish_service_period')
            group.get_by_label('Заголовок свидетельства').fill('Браузерное свидетельство служения')
            group.get_by_label('Сведения из источника').fill('Подтверждённое служение с 1900 по 1903 год')
            group.get_by_label('Год',exact=True).fill('1900')
            group.get_by_label('Конец: год',exact=True).fill('1903')
            person=group.get_by_label('Член причта',exact=True)
            person.select_option(str(ids['person']),timeout=20000)
            group.get_by_label('Роль в причте',exact=True).select_option('rector')
            source=group.get_by_label('Источник свидетельства',exact=True)
            source.select_option(str(ids['source']),timeout=20000)
            group.get_by_label('Точная цитата',exact=True).select_option(str(ids['citation']),timeout=20000)
            group.get_by_role('button',name='Добавить вариант',exact=True).click()
            variant=group.locator('details').filter(has=page.get_by_text('Браузерное свидетельство служения · Не оценено',exact=True)).last
            expect(variant).to_be_visible(timeout=20000)
            anonymous=browser.new_page()
            assert anonymous.goto(origin+public+'?year=1901',wait_until='domcontentloaded').ok
            expect(anonymous.locator('.parish-history')).not_to_contain_text('Браузерное свидетельство служения')
            anonymous.close()
            variant.locator('summary').first.click()
            variant.get_by_label('Научный статус').select_option('confirmed')
            variant.get_by_label('Разрешить публичное отображение').check()
            variant.get_by_label('Аргументация').fill('Проверено по учебной клировой ведомости')
            variant.locator('input[type=checkbox][data-draft-field^=evidence]').first.check()
            variant.get_by_role('button',name='Сохранить оценку').click()
            expect(group.get_by_text('Браузерное свидетельство служения · Подтверждено',exact=True)).to_be_visible(timeout=20000)
            page.screenshot(path=out/'parish-editor.png')
        finally: browser.close()
        for browser_type,width in ((pw.chromium,390),(pw.firefox,1440)):
            browser=browser_type.launch()
            try:
                page=browser.new_page(viewport={"width":width,"height":900})
                assert page.goto(origin+public,wait_until='domcontentloaded').ok
                section=page.locator('.parish-history')
                section.get_by_label('Год').fill('1901')
                section.get_by_role('button',name='Показать').click()
                expect(section).to_contain_text('Учебный настоятель — Настоятель')
                expect(section).to_contain_text('Браузерное свидетельство служения')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                section.screenshot(path=out/f'parish-{browser_type.name}-{width}.png')
                section.get_by_label('Год').fill('1904')
                section.get_by_role('button',name='Показать').click()
                expect(section).not_to_contain_text('Браузерное свидетельство служения')
                print(f'A05 {browser_type.name} {width}px: редактор, выбор года, отсутствие переполнения PASS',flush=True)
            finally: browser.close()
    with SessionFactory() as db:
        assert db.get(Article, ids['article']).content == '<p>Текст не меняется.</p>'
