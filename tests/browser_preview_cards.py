"""Обложки при публикации и карточка внимания через штатные формы."""
import json
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin
from uuid import uuid4

from flask import url_for
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from components.models import Article, User
from database import SessionFactory
from setting import config
from utils.image_processor import preview_image_is_valid


def check_preview_cards(app, origin, out, profiles=(("chromium", 390), ("firefox", 1440)), *, native_form=False):
    report = []
    with sync_playwright() as pw:
        for engine, width in profiles:
            suffix = uuid4().hex[:8]
            username = f"cover-editor-{suffix}"
            slug = f"cover-article-{suffix}"
            with SessionFactory() as db:
                user = User(username=username, email=f"{username}@example.test", hash_password="fixture-disabled",
                            user_data={"role": "editor"})
                legacy = Article(title="Лабораторная статья без обложки", slug=f"legacy-{slug}",
                                 content="<p>Исторический материал</p>", status="published", author=user)
                db.add(legacy)
                db.commit()
                user_id, legacy_id = user.id, legacy.id
            with app.test_request_context("/"):
                dashboard = url_for("admin.dashboard")
                create = url_for("admin.articles_create")
                edit_legacy = url_for("admin.articles_edit", article_id=legacy_id)
            cookie = app.session_interface.get_signing_serializer(app).dumps({
                "user_id": user_id, "username": username, "session_version": 0,
            })
            browser = getattr(pw, engine).launch()
            context = browser.new_context(viewport={"width": width, "height": 900})
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie, "url": origin}])
            try:
                page = context.new_page()
                def inspect_dashboard(missing):
                    assert page.goto(urljoin(origin, dashboard)).ok
                    card = page.get_by_role("button", name="Без изображения", exact=False)
                    expect(card).to_have_count(1 if missing else 0)
                    if missing:
                        expect(card.locator(".value")).to_have_text("1")
                    assert page.locator(".quality-grid .quality-card").count() == (5 if missing else 4)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                    page.locator(".content-health").screenshot(path=str(out / f"preview-card-{engine}-{width}-{missing}.png"))
                def save():
                    if not native_form:
                        page.locator('[data-article-tab="content"]').click()
                    with page.expect_navigation():
                        page.locator("#save-btn").click()
                inspect_dashboard(True)
                page.goto(urljoin(origin, edit_legacy))
                if native_form:
                    assert "Исторический материал" in page.locator('textarea[name="content"]').input_value()
                else:
                    expect(page.locator(".ql-editor")).to_contain_text("Исторический материал")
                save()
                with SessionFactory() as db:
                    assert preview_image_is_valid(db.get(Article, legacy_id).preview_image)
                inspect_dashboard(False)
                page.goto(urljoin(origin, create))
                page.locator("#title").fill("Лабораторная новая статья")
                if native_form:
                    page.locator('textarea[name="content"]').evaluate("e => e.value = '<p>Текст новой статьи</p>'")
                    page.locator("#slug").evaluate("(e, value) => e.value = value", slug)
                else:
                    page.locator(".ql-editor").fill("Текст новой статьи")
                    page.locator('[data-article-tab="publication"]').click()
                    page.locator("#slug").fill(slug)
                save()
                with SessionFactory() as db:
                    article = db.query(Article).filter_by(slug=slug).one()
                    article_id = article.id
                    assert preview_image_is_valid(article.preview_image)
                    with Image.open(Path(config.UPLOAD_FOLDER) / article.preview_image) as cover:
                        assert (cover.format, cover.size) == ("WEBP", (1600, 900))
                with app.test_request_context("/"):
                    edit = url_for("admin.articles_edit", article_id=article_id)
                page.goto(urljoin(origin, edit))
                if not native_form:
                    page.locator('[data-article-tab="preview"]').click()
                image = BytesIO()
                Image.new("RGB", (40, 40), "red").save(image, "PNG")
                page.locator('input[name="preview"]').set_input_files({
                    "name": "fixture.png", "mimeType": "image/png", "buffer": image.getvalue(),
                })
                save()
                with SessionFactory() as db:
                    uploaded = db.get(Article, article_id).preview_image
                    assert preview_image_is_valid(uploaded)
                    old_bytes = (Path(config.UPLOAD_FOLDER) / uploaded).read_bytes()
                page.goto(urljoin(origin, edit))
                if not native_form:
                    page.locator('[data-article-tab="preview"]').click()
                if native_form:
                    page.locator('input[name="remove_preview"]').evaluate("e => e.checked = true")
                else:
                    page.get_by_label("Удалить текущее изображение").check()
                save()
                with SessionFactory() as db:
                    replacement = db.get(Article, article_id).preview_image
                    assert replacement != uploaded and preview_image_is_valid(replacement)
                    assert (Path(config.UPLOAD_FOLDER) / uploaded).read_bytes() == old_bytes
                    with Image.open(Path(config.UPLOAD_FOLDER) / replacement) as cover:
                        assert (cover.format, cover.size) == ("WEBP", (1600, 900))
                inspect_dashboard(False)
                report.append({"engine": engine, "width": width, "create": True, "replacement": True,
                               "old_file_preserved": True, "empty_card_hidden": True,
                               "missing_card_visible": True, "overflow": False, "entry_point": "native_form" if native_form else "quill"})
            finally:
                context.close()
                browser.close()
    (out / "preview-cards-browser.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Preview card acceptance:", json.dumps(report, ensure_ascii=False), flush=True)
