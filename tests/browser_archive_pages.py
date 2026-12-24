"""Приёмка электронного архива через реальные формы Flask, PG и Redis."""
import json
from io import BytesIO
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from PIL import Image
from playwright.sync_api import sync_playwright
from sqlalchemy import select

from components.models import ArchivePage, Article, ArticleCitation, ResearchSource, User
from database import SessionFactory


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
                db.add(citation)
                db.commit()
                source_id = source.id
            data = BytesIO()
            Image.new("RGB", (850, 1200), (170, 140, 105)).save(data, "PNG")
            with app.test_request_context("/"):
                source_path = url_for("admin.archive_source_pages", source_id=source_id)
                article_path = url_for("public.article_detail", article_slug=slug)

            browser = engine.launch(headless=True)
            ctx = browser.new_context(viewport={"width": width, "height": 900})
            ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
            anon = browser.new_context(viewport={"width": width, "height": 900})
            anon.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page = ctx.new_page()
                page.goto(urljoin(origin, login_path), wait_until="domcontentloaded")
                page.locator('input[name="username_or_email"]').fill(login)
                page.locator('input[name="password"]').fill(password)
                page.locator('form').locator('input[type="submit"],button[type="submit"]').first.click()
                page.goto(urljoin(origin, archive_path), wait_until="domcontentloaded")
                page.locator('input[name="q"]').fill(suffix)
                with page.expect_navigation():
                    page.get_by_role("button", name="Найти", exact=True).click()
                page.get_by_role("link", name="Лабораторный скан " + suffix, exact=True).click()
                page.wait_for_url(urljoin(origin, source_path))
                assert page.get_by_role("heading", name="Добавить скан").is_visible()
                page.locator('select[name="kind"]').select_option("metric")
                page.locator('input[name="repository"]').fill("Лабораторный архив")
                page.locator('input[name="fund"]').fill("01")
                with page.expect_navigation():
                    page.get_by_role("button", name="Сохранить классификацию").click()
                assert page.locator('input[name="fund"]').input_value() == "01"
                assert page.locator('input[name="version"]').input_value() == "1"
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
                with page.expect_navigation():
                    page.get_by_role("button", name="Разрешить публикацию").click()
                public_article = anon.new_page()
                public_article.goto(urljoin(origin, article_path), wait_until="domcontentloaded")
                public_article.get_by_role("link", name="Скан страницы", exact=True).first.click()
                public_article.wait_for_url(urljoin(origin, detail_path))
                image = public_article.locator("figure img")
                image.wait_for(state="visible")
                public_article.wait_for_function("document.querySelector('figure img')?.naturalWidth === 850")
                assert public_article.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                assert anon.request.get(urljoin(origin, scan_path)).body() == data.getvalue()
                public_article.screenshot(path=str(out / f"a0701-public-{width}.png"))
                with page.expect_navigation():
                    page.get_by_role("button", name="Отозвать публикацию").click()
                assert anon.request.get(urljoin(origin, scan_path)).status == 404
                assert anon.request.get(urljoin(origin, detail_path)).status == 404
                results.append({"engine": engine.name, "width": width, "upload": True,
                                "private_denied": True, "page_link": True, "image": True,
                                "withdrawn": True, "classification": True, "classification_filter": True, "overflow": False})
            finally:
                anon.close()
                ctx.close()
                browser.close()
    print("A0701 browser:", json.dumps(results, ensure_ascii=False), flush=True)
