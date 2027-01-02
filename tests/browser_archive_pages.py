"""Приёмка электронного архива через реальные формы Flask, PG и Redis."""
import json
import os
from pathlib import Path
from io import BytesIO
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright
from sqlalchemy import select

from components.models import ArchiveOCR, ArchiveOCRReview, ArchivePage, Article, ArticleCitation, HistoricalEntity, ResearchSuggestion, ResearchSource, User
from database import SessionFactory
from services.archive_ocr import process_one
from browser_admin_fields import assert_admin_fields
from browser_admin_settings_style import assert_settings_ui
from djvu_fixture import synthetic_djvu


def check_archive_pages(app, origin, out):
    with app.test_request_context("/"):
        login_path = url_for("auth.login")
        archive_path = url_for("admin.archive_sources")
    results = []
    with sync_playwright() as runtime:
        for engine, width in ((runtime.chromium, 390), (runtime.firefox, 1440)):
            suffix = uuid4().hex[:8]
            login = "archive70-" + suffix
            password = "fixture-user-password"
            slug = "archive70-browser-" + suffix
            with SessionFactory() as db:
                admin = User.create_user(db, login, f"{login}@example.test", password, role="admin")
                source = ResearchSource(title="Лабораторный скан " + suffix, source_type="archive",
                                        archive_code="Ф. 1 Оп. 2", fingerprint=uuid4().hex)
                article = Article(title="Лабораторная статья", slug=slug, status="published",
                                  content="<p>Синтетический архив</p>", author_id=admin.id)
                citation = ArticleCitation(source=source, article=article, pages="12")
                entity = HistoricalEntity(kind="person",canonical_name="Лабораторная персона "+suffix,slug="ocr-person-"+suffix)
                db.add_all([citation,entity])
                db.commit()
                entity_id = entity.id
                article_id = article.id
                source_id = source.id
            data = BytesIO()
            synthetic = Image.new("RGB", (850, 1200), (239, 230, 205))
            draw = ImageDraw.Draw(synthetic)
            title_font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 36)
            text_font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 35)
            draw.text((90,90),'СИНТЕТИЧЕСКИЙ СКАН',font=title_font,fill=(60,48,35))
            draw.line((90,160,760,160),fill=(100,80,54),width=2)
            draw.text((170,250),'Ѳеодоръ: проверенное мѣсто',font=text_font,fill=(60,48,35))
            draw.text((90,420),'Условная печатная запись 1910 г.',font=text_font,fill=(60,48,35))
            synthetic.save(data, "PNG")
            with app.test_request_context("/"):
                source_path = url_for("admin.archive_source_pages", source_id=source_id)
                article_path = url_for("public.article_detail", article_slug=slug)

            browser = engine.launch(headless=True)
            ctx = browser.new_context(viewport={"width": width, "height": 900})
            def admin_route(route):
                url=route.request.url
                # Используем тот же закреплённый Quill, что редактор статьи.
                if url.startswith("https://cdn.jsdelivr.net/npm/quill@2.0.3/dist/") and url.split("/")[-1] in ("quill.min.js","quill.snow.css"):
                    if os.getenv("BROWSER_QUILL_FIXTURE_DIR"):
                        route.fulfill(path=Path(os.environ["BROWSER_QUILL_FIXTURE_DIR"])/url.split("/")[-1])
                    else:
                        route.continue_()
                elif url.startswith(origin + "/"):route.continue_()
                else:route.abort()
            ctx.route("**/*", admin_route)
            anon = browser.new_context(viewport={"width": width, "height": 900})
            anon.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page = ctx.new_page()
                page.goto(urljoin(origin, login_path), wait_until="domcontentloaded")
                page.locator('input[name="username_or_email"]').fill(login)
                page.locator('input[name="password"]').fill(password)
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.goto(urljoin(origin, archive_path), wait_until="domcontentloaded")
                assert_settings_ui(page,expect_lists=True)
                page.screenshot(path=str(out/f"archive-results-{width}.png"),full_page=True)
                assert_admin_fields(page.locator(".admin-page"))
                page.locator('input[name="q"]').fill(suffix)
                with page.expect_navigation():
                    page.get_by_role("button", name="Найти", exact=True).click()
                page.get_by_role("link", name="Лабораторный скан " + suffix, exact=True).click()
                page.wait_for_url(urljoin(origin, source_path))
                assert_settings_ui(page)
                assert page.get_by_role("heading", name="Добавить скан").is_visible()
                assert_admin_fields(page.locator(".admin-page"))
                page.locator('select[name="kind"]').select_option("metric")
                page.locator('input[name="repository"]').fill("Лабораторный архив")
                page.locator('input[name="fund"]').fill("01")
                with page.expect_navigation():
                    page.get_by_role("button", name="Сохранить классификацию").click()
                assert page.locator('input[name="fund"]').input_value() == "01"
                classify_form = page.locator("form").filter(has=page.get_by_role("button", name="Сохранить классификацию", exact=True))
                publication_form = page.locator("form").filter(has=page.get_by_role("button", name="Разрешить самостоятельную публикацию", exact=True))
                assert classify_form.locator('input[name="version"]').input_value() == "1"
                assert publication_form.locator('input[name="version"]').input_value() == "1"
                page.goto(urljoin(origin, archive_path), wait_until="domcontentloaded")
                page.locator('input[name="q"]').fill(suffix)
                page.locator('select[name="kind"]').select_option("metric")
                page.locator('input[name="fund"]').fill("01")
                with page.expect_navigation():
                    page.get_by_role("button", name="Найти", exact=True).click()
                page.get_by_role("link", name="Лабораторный скан " + suffix, exact=True).click()
                page.wait_for_url(urljoin(origin, source_path))
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.locator('input[name="locator"]').fill("12")
                page.locator('input[name="scan"]').set_input_files({
                    "name": "synthetic.png", "mimeType": "image/png", "buffer": data.getvalue(),
                })
                with page.expect_navigation():
                    page.get_by_role("button", name="Добавить страницу").click()
                assert page.get_by_text("Закрыта", exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.screenshot(path=str(out / f"a0701-admin-{width}.png"))
                with SessionFactory() as db:
                    page_id = db.scalar(select(ArchivePage.id).where(ArchivePage.source_id == source_id))
                    assert page_id is not None
                with app.test_request_context("/"):
                    scan_path = url_for("public.archive_page_image", source_id=source_id, page_id=page_id)
                    detail_path = url_for("public.archive_page_detail", source_id=source_id, page_id=page_id)
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                # OCR остаётся закрытым даже после ручной проверки и публикации скана.
                page.get_by_role("link", name="OCR / транскрипция").click()
                ocr_url = page.url
                assert_settings_ui(page)
                assert anon.request.get(ocr_url, max_redirects=0).status != 200
                page.locator('select[name="ocr_profile"]').select_option("grc")
                assert_admin_fields(page.locator('.admin-page'))
                page.screenshot(path=str(out / f'a065-ocr-profiles-{width}.png'),full_page=True)
                with page.expect_navigation():
                    page.get_by_role("button", name="Запустить OCR").click()
                assert page.get_by_text("В очереди", exact=True).is_visible()
                assert page.get_by_text("Профиль: Древнегреческий.",exact=True).is_visible()
                assert process_one(SessionFactory, lambda raw, profile: ("Синтетическое мѣсто", "fixture/browser", None))
                page.reload(wait_until="domcontentloaded")
                page.locator('textarea[name="transcription"]').fill("Ѳеодоръ: проверенное мѣсто")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                assert_admin_fields(page.locator(".admin-page"))
                page.screenshot(path=str(out / f"a061-ocr-review-{width}.png"))
                with page.expect_navigation():
                    page.get_by_role("button", name="Подтвердить транскрипцию").click()
                assert page.get_by_text("Транскрипция проверена", exact=False).is_visible()
                # Реальное выделение проверенного текста и области в координатах оригинала.
                preview = page.locator('[data-ocr-image]')
                preview.wait_for(state='visible')
                page.wait_for_function("document.querySelector('[data-ocr-image]').naturalWidth > 0")
                assert anon.request.get(preview.get_attribute('src') if preview.get_attribute('src').startswith(origin) else urljoin(origin, preview.get_attribute('src')), max_redirects=0).status != 200
                source_text = page.locator('[data-ocr-source]')
                source_text.evaluate("el=>{el.focus();el.setSelectionRange(0,7);}")
                page.get_by_role('button',name='Использовать выделенный текст').click()
                assert page.locator('textarea[name="quote"]').input_value() == 'Ѳеодоръ'
                page.get_by_role('button',name='Выделить область на скане').click()
                preview.scroll_into_view_if_needed()
                box=preview.bounding_box()
                assert box and box['width']>0 and box['height']>0
                page.mouse.move(box['x']+box['width']*.2,box['y']+box['height']*.2)
                page.mouse.down()
                page.mouse.move(box['x']+box['width']*.5,box['y']+box['height']*.4,steps=5)
                page.mouse.up()
                for name,expected in [('x',170),('y',240),('width',255),('height',240)]:
                    assert abs(int(page.locator(f'[data-ocr-fragment-form] input[name="{name}"]').input_value())-expected)<=5
                assert page.locator('[data-ocr-overlay]').is_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                page.evaluate('window.scrollTo(0,0); document.activeElement?.blur()')
                if page.locator('.flashes .flash').count():
                    page.locator('.flashes .flash').last.wait_for(state='hidden',timeout=8000)
                page.screenshot(path=str(out / f'a062-ocr-selection-{width}.png'),full_page=True)
                with page.expect_navigation():
                    page.get_by_role('button',name='Сохранить закрытый фрагмент').click()
                assert page.locator('.archive-ocr-fragment').count()==1
                assert 'Ѳеодоръ' in page.locator('.archive-ocr-fragment').inner_text()
                page.get_by_role('button',name='Показать область').click()
                assert page.locator('[data-ocr-overlay]').is_visible()
                # A06.3: связать только с реальной статьёй и точной существующей цитатой.
                page.get_by_role('link',name='В научную очередь').click()
                assert_settings_ui(page)
                page.get_by_role('link',name='Выбрать ссылку').click()
                page.locator('input[name="entity_q"]').fill(suffix)
                with page.expect_navigation():
                    page.get_by_role('button',name='Найти сущность').click()
                page.locator('select[name="entity_id"]').select_option(str(entity_id))
                page.locator('textarea[name="excerpt"]').fill('Синтетический архив')
                page.locator('textarea[name="reason"]').fill('Синтетическая научная гипотеза')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                assert_admin_fields(page.locator('.admin-page'))
                page.screenshot(path=str(out / f'a063-ocr-proposal-{width}.png'),full_page=True)
                with page.expect_navigation():
                    page.get_by_role('button',name='Создать закрытый кандидат').click()
                page.locator('[data-article-tab="research"]').click()
                candidate=page.locator('.research-suggestion').filter(has_text='Закрытый OCR-кандидат: Лабораторная персона '+suffix)
                candidate.wait_for(state='visible',timeout=20000)
                assert 'Ѳеодоръ' in candidate.inner_text()
                candidate.get_by_text('Разрешить вопрос',exact=True).click()
                candidate.get_by_label('Решение').select_option('accept')
                candidate.get_by_label('Аргументация').fill('Подтверждена проверяемая гипотеза, не факт')
                candidate.get_by_role('button',name='Сохранить решение').click()
                page.locator('select[aria-label="Состояние вопросов"]').select_option('resolved')
                candidate.get_by_text('Ручной кандидат · рассмотрен',exact=True).wait_for(state='visible')
                with SessionFactory() as db:
                    question=db.query(ResearchSuggestion).filter_by(article_id=article_id,suggestion_type='ocr_entity').one()
                    assert question.status=='accepted'
                    assert db.get(Article,article_id).content=='<p>Синтетический архив</p>'
                page.goto(ocr_url,wait_until='domcontentloaded')
                page.get_by_text('Уточнить транскрипцию',exact=True).click()
                page.locator('textarea[name="transcription"]').fill('Ѳеодоръ: проверенное мѣсто, уточнено')
                page.locator('input[name="reason"]').fill('Синтетическое уточнение по скану')
                with page.expect_navigation():
                    page.get_by_role('button',name='Подтвердить уточнение').click()
                assert 'уточнено' in page.locator('[data-ocr-source]').input_value()
                assert page.get_by_text('Фрагментов для этой версии пока нет.').is_visible()
                page.get_by_role('link',name='Версия проверки 1',exact=True).click()
                page.get_by_text('Прежняя версия доступна только для чтения.',exact=False).wait_for(state='visible')
                assert 'уточнено' not in page.locator('[data-ocr-source]').input_value()
                page.get_by_role('button',name='Показать область').wait_for(state='visible')
                assert page.locator('[data-ocr-fragment-form]').count()==0
                page.evaluate('window.scrollTo(0,0); document.activeElement?.blur()')
                page.screenshot(path=str(out / f'a062-ocr-history-{width}.png'),full_page=True)
                page.get_by_role("link", name="К страницам источника").click()
                page.wait_for_url(urljoin(origin, source_path))
                page.locator('input[name="ocr_q"]').fill("Феодор")
                with page.expect_navigation():
                    page.get_by_role("button", name="Найти", exact=True).click()
                assert page.get_by_role("link", name="OCR / транскрипция").is_visible()
                page.goto(urljoin(origin, source_path), wait_until="domcontentloaded")
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                with page.expect_navigation():
                    page.get_by_role("button", name="Разрешить публикацию", exact=True).click()
                public_article = anon.new_page()
                public_article.goto(urljoin(origin, article_path), wait_until="domcontentloaded")
                public_article.get_by_role("link", name="Скан страницы", exact=True).first.click()
                public_article.wait_for_url(urljoin(origin, detail_path))
                image = public_article.locator("figure img")
                image.wait_for(state="visible")
                public_article.wait_for_function("document.querySelector('figure img')?.naturalWidth === 850")
                assert public_article.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                assert anon.request.get(urljoin(origin, scan_path)).body() == data.getvalue()
                assert "проверенное мѣсто" not in public_article.content()
                public_article.screenshot(path=str(out / f"a0701-public-{width}.png"))
                with page.expect_navigation():
                    page.get_by_role("button", name="Отозвать публикацию", exact=True).click()
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                assert anon.request.get(urljoin(origin, detail_path)).status == 404
                # Самостоятельная публикация без открытой цитаты.
                with SessionFactory() as db:
                    citation = db.scalar(select(ArticleCitation).where(ArticleCitation.source_id == source_id))
                    db.delete(citation)
                    db.commit()
                with app.test_request_context("/"):
                    card_path = url_for("public.source_detail", source_id=source_id)
                    history_path = url_for("admin.archive_history", source_id=source_id, page_id=page_id)
                    old_image_path = url_for("admin.archive_revision_image", source_id=source_id, page_id=page_id, revision=1)
                assert anon.request.get(urljoin(origin, card_path)).status == 404
                with page.expect_navigation():
                    page.get_by_role("button", name="Разрешить самостоятельную публикацию", exact=True).click()
                assert anon.request.get(urljoin(origin, card_path)).status == 200
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                with page.expect_navigation():
                    page.get_by_role("button", name="Разрешить публикацию", exact=True).click()
                assert anon.request.get(urljoin(origin, scan_path)).body() == data.getvalue()
                new_data = BytesIO()
                Image.new("RGB", (850, 1200), (100, 160, 105)).save(new_data, "JPEG")
                page.get_by_text("Заменить скан", exact=True).click()
                replace_form = page.locator("details form")
                replace_form.locator('input[name="reason"]').fill("Синтетическое исправление")
                replace_form.locator('input[name="scan"]').set_input_files({
                    "name": "new.jpg", "mimeType": "image/jpeg", "buffer": new_data.getvalue(),
                })
                with page.expect_navigation():
                    page.get_by_role("button", name="Сохранить новую версию", exact=True).click()
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                assert page.get_by_text("Закрыта", exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.get_by_role("link", name="История скана").click()
                page.wait_for_url(urljoin(origin, history_path))
                assert_settings_ui(page)
                assert page.get_by_text("Синтетическое исправление").is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                assert ctx.request.get(urljoin(origin, old_image_path)).body() == data.getvalue()
                assert anon.request.get(urljoin(origin, old_image_path), max_redirects=0).status != 200
                page.screenshot(path=str(out / f"a0703-history-{width}.png"))
                page.get_by_role('link',name='OCR / транскрипция прежней версии').click()
                page.get_by_text('Прежняя версия доступна только для чтения.',exact=False).wait_for(state='visible')
                page.get_by_role('link',name='Версия проверки 1',exact=True).click()
                page.get_by_role('button',name='Показать область').wait_for(state='visible')
                assert page.locator('[data-ocr-fragment-form]').count()==0
                page.get_by_role("link", name="К страницам источника").click()
                page.wait_for_url(urljoin(origin, source_path))
                with page.expect_navigation():
                    page.get_by_role("button", name="Разрешить публикацию", exact=True).click()
                assert anon.request.get(urljoin(origin, scan_path)).body() == new_data.getvalue()
                with page.expect_navigation():
                    page.get_by_role("button", name="Отозвать самостоятельную публикацию").click()
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                assert anon.request.get(urljoin(origin, card_path)).status == 404
                # P2: failed machine OCR does not block explicit verified manual transcription.
                # Standalone withdrawal does not necessarily change the underlying scan flag.
                with SessionFactory() as db:
                    previous_visibility=db.get(ArchivePage,page_id).is_public
                page.get_by_role('link',name='OCR / транскрипция',exact=True).click()
                page.locator('select[name="ocr_profile"]').select_option('old-slavonic')
                with page.expect_navigation():
                    page.get_by_role('button',name='Запустить OCR',exact=True).click()
                assert process_one(SessionFactory)
                page.reload(wait_until='domcontentloaded')
                page.get_by_text('Не удалось распознать',exact=True).wait_for(state='visible')
                assert page.get_by_text('Для этого профиля пока нет поддерживаемой модели.',exact=True).is_visible()
                page.get_by_text('Ввести транскрипцию вручную',exact=True).click()
                manual=page.locator('[data-ocr-manual-form]')
                manual.locator('textarea[name="transcription"]').fill('Ѳеодоръ: ручной синтетический текст')
                manual.locator('input[name="reason"]').fill('Сверено по лабораторному оригиналу')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                assert_admin_fields(page.locator('.admin-page'))
                page.screenshot(path=str(out / f'a064-ocr-manual-{width}.png'),full_page=True)
                with page.expect_navigation():
                    manual.get_by_role('button',name='Подтвердить ручную транскрипцию').click()
                page.get_by_text('Источник транскрипции: ручной ввод по оригиналу',exact=False).wait_for(state='visible')
                assert page.get_by_text('Исходный результат OCR (без исправлений)',exact=True).count()==0
                assert 'ручной синтетический текст' in page.locator('[data-ocr-source]').input_value()
                assert anon.request.get(page.url,max_redirects=0).status != 200
                with SessionFactory() as db:
                    job=db.get(ArchiveOCR,(page_id,2))
                    assert job.manual_transcription and job.raw_text is None and job.engine is None and job.error_code=='profile_unsupported' and job.ocr_profile=='old-slavonic'
                    assert db.get(ArchiveOCRReview,(page_id,2,1)).text=='Ѳеодоръ: ручной синтетический текст'
                    assert db.get(ArchivePage,page_id).is_public==previous_visibility
                assert anon.request.get(urljoin(origin, scan_path)).status==404
                fragment_form=page.locator('[data-ocr-fragment-form]')
                for key,value in [('x','5'),('y','5'),('width','30'),('height','30')]:
                    fragment_form.locator(f'input[name="{key}"]').fill(value)
                fragment_form.locator('textarea[name="quote"]').fill('Ѳеодоръ')
                with page.expect_navigation():
                    fragment_form.get_by_role('button',name='Сохранить закрытый фрагмент').click()
                assert page.locator('.archive-ocr-fragment').count()==1
                assert page.get_by_role('link',name='В научную очередь').is_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                page.screenshot(path=str(out / f'a064-ocr-manual-reviewed-{width}.png'),full_page=True)
                # DjVu: one public leaf never grants the whole book.
                book = synthetic_djvu()
                page.goto(urljoin(origin, source_path), wait_until="domcontentloaded")
                upload_form = page.locator("form").filter(has=page.get_by_role("button", name="Добавить страницу", exact=True))
                for position in (2, 3):
                    upload_form.locator('input[name="locator"]').fill(str(11+position))
                    upload_form.locator('input[name="position"]').fill(str(position))
                    upload_form.locator('input[name="djvu_page"]').fill(str(position-1))
                    upload_form.locator('input[name="scan"]').set_input_files({
                        "name": "synthetic.djvu", "mimeType": "image/vnd.djvu", "buffer": book,
                    })
                    with page.expect_navigation():
                        upload_form.get_by_role("button", name="Добавить страницу").click()
                assert_admin_fields(page.locator(".admin-page"))
                with SessionFactory() as db:
                    leaves = db.scalars(select(ArchivePage).where(ArchivePage.source_id==source_id,
                        ArchivePage.djvu_sha256.is_not(None)).order_by(ArchivePage.position)).all()
                    assert len(leaves)==2 and leaves[0].djvu_sha256==leaves[1].djvu_sha256
                    first_leaf, second_leaf = leaves
                    first_id, second_id = first_leaf.id, second_leaf.id
                    first_raster=first_leaf.scan_data
                first_row = page.locator(".admin-stack").filter(has=page.get_by_text("2. С. 13",exact=True))
                assert first_row.get_by_role("link",name="Скачать исходный DjVu",exact=False).is_visible()
                download = first_row.get_by_role("link",name="Скачать исходный DjVu",exact=False).get_attribute("href")
                assert ctx.request.get(urljoin(origin, download)).body()==book
                assert anon.request.get(urljoin(origin, download),max_redirects=0).status!=200
                with page.expect_navigation():
                    page.get_by_role("button",name="Разрешить самостоятельную публикацию",exact=True).click()
                with page.expect_navigation():
                    first_row.get_by_role("button",name="Разрешить публикацию",exact=True).click()
                with app.test_request_context("/"):
                    first_image=url_for("public.archive_page_image",source_id=source_id,page_id=first_id)
                    second_image=url_for("public.archive_page_image",source_id=source_id,page_id=second_id)
                    first_detail=url_for("public.archive_page_detail",source_id=source_id,page_id=first_id)
                assert anon.request.get(urljoin(origin,second_image)).status==404
                assert anon.request.get(urljoin(origin,first_image)+"?original=1").body()==first_raster
                public_article.goto(urljoin(origin,first_detail),wait_until="domcontentloaded")
                public_article.wait_for_function("document.querySelector('figure img')?.naturalWidth === 800")
                assert public_article.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                public_article.screenshot(path=str(out / f"a18-djvu-public-{width}.png"))
                page.screenshot(path=str(out / f"a18-djvu-admin-{width}.png"),full_page=True)
                results.append({"engine": engine.name, "width": width, "upload": True,
                                "private_denied": True, "page_link": True, "image": True,
                                "withdrawn": True, "classification": True, "classification_filter": True, "standalone": True, "replacement_history": True, "standalone_withdrawn": True, "ocr_review_private": True, "ocr_fragment_history": True, "ocr_entity_proposal": True, "ocr_manual_fallback":True, "djvu": True, "overflow": False})
            finally:
                anon.close()
                ctx.close()
                browser.close()
    print("A0701 browser:", json.dumps(results, ensure_ascii=False), flush=True)
