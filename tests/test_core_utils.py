import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
from markupsafe import Markup
from PIL import Image
from werkzeug.datastructures import FileStorage

from services.content_quality import ContentQualityService
from utils.date_convertor import format_datetime_ru, local_datetime
from utils.html_sanitizer import safe_rich_html, sanitize_rich_html
from utils.image_processor import _save_image_as_webp, generate_article_preview
from utils.seo import (
    article_public_path,
    article_public_url,
    canonical_redirect_target,
    canonical_request_url,
    public_base_url,
    public_url_for,
    request_is_effectively_secure,
)
from utils.slug import generate_slug


class SlugTests(unittest.TestCase):
    def test_transliterates_russian_and_normalizes_punctuation(self):
        self.assertEqual(generate_slug("Храм св. Николая — 2026!"), "khram-sv-nikolaya-2026")
        self.assertEqual(generate_slug("Ёлка и подъезд"), "elka-i-podezd")

    def test_empty_slug_has_stable_fallback(self):
        self.assertEqual(generate_slug("!!!"), "untitled-tag")


class HtmlSanitizerTests(unittest.TestCase):
    def test_removes_active_content_and_unsafe_attributes(self):
        value = (
            '<p onclick="evil()">Текст</p>'
            '<script>alert(1)</script>'
            '<a href="javascript:alert(1)" target="_blank">ссылка</a>'
        )
        cleaned = sanitize_rich_html(value)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("javascript:", cleaned)
        self.assertIn('rel="noopener noreferrer"', cleaned)

    def test_keeps_allowed_markup_and_returns_markup_for_templates(self):
        cleaned = sanitize_rich_html('<p><strong>История</strong></p>')
        self.assertIn("<strong>История</strong>", cleaned)
        self.assertIsInstance(safe_rich_html(cleaned), Markup)


class DateConverterTests(unittest.TestCase):
    def test_naive_datetime_is_treated_as_utc(self):
        value = datetime(2026, 1, 1, 0, 0, 0)
        self.assertEqual(
            local_datetime(value, format="%Y-%m-%d %H:%M", tz="Europe/Moscow"),
            "2026-01-01 03:00",
        )

    def test_aware_datetime_and_empty_value(self):
        value = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(local_datetime(None), "")
        self.assertEqual(
            local_datetime(value, format="%H:%M", tz="UTC"),
            "00:00",
        )

    def test_russian_formatter_falls_back_when_locale_is_unavailable(self):
        value = datetime(2026, 9, 13)
        with patch("utils.date_convertor.locale.setlocale", side_effect=[Exception("missing"), ""]):
            self.assertEqual(format_datetime_ru(value, format="%Y"), "2026")


class ContentQualityTests(unittest.TestCase):
    def test_clean_text_handles_html_nbsp_and_whitespace(self):
        self.assertEqual(ContentQualityService.clean_text("<p>  Иван&nbsp; Петров </p>"), "Иван Петров")
        self.assertTrue(ContentQualityService.is_empty("<p><br></p>"))
        self.assertEqual(ContentQualityService.text_length("<b>123</b>"), 3)

    def test_public_visible_text_preserves_inline_and_separates_blocks(self):
        cases = (
            ("Воро<strong>неж</strong>", "Воронеж"),
            ("189<span>9</span> год", "1899 год"),
            ("<strong>Петров</strong>, иерей", "Петров, иерей"),
            ("<p>А<strong>Б</strong>&nbsp; В.</p><div><h2>Г</h2>Д<br>Е</div>", "АБ В. Г Д Е"),
            ("<ul><li>Первый</li><li>Второй</li></ul><table><tr><td>1899</td><td>год</td></tr></table>", "Первый Второй 1899 год"),
            ("Воро<span hidden>СЕКРЕТ</span><em>неж</em>,<br> город<script>скрыто</script>", "Воронеж, город"),
            ("<p>а <strong>б</strong> в</p><!-- invisible --><p>г</p>", "а б в г"),
            ("19<sup>99</sup> г.", "1999 г."),
        )
        for html, expected in cases:
            with self.subTest(html=html):
                self.assertEqual(expected, ContentQualityService.clean_text(html, visible_only=True))
        # Historical quality/length calculations retain their existing contract.
        self.assertEqual("Воро неж", ContentQualityService.clean_text("Воро<strong>неж</strong>"))
        self.assertEqual("Петров , иерей", ContentQualityService.clean_text("<strong>Петров</strong>, иерей"))

    def test_description_uses_text_truncation_and_title_fallback(self):
        article = SimpleNamespace(content="<p>Короткий текст</p>", title="Заголовок")
        self.assertEqual(ContentQualityService.generate_description(article), "Короткий текст")

        long_text = "слово " * 40
        article.content = f"<p>{long_text}</p>"
        description = ContentQualityService.generate_description(article)
        self.assertLessEqual(len(description), 163)
        self.assertTrue(description.endswith("..."))

        article.content = "<p><br></p>"
        self.assertEqual(ContentQualityService.generate_description(article), "Заголовок")

    def test_check_article_reports_quality_flags(self):
        article = SimpleNamespace(
            content="<p>Текст</p>", preview_image="cover.webp", category_id=7
        )
        result = ContentQualityService.check_article(article)
        self.assertFalse(result["empty"])
        self.assertTrue(result["short"])
        self.assertTrue(result["has_preview"])
        self.assertTrue(result["has_category"])
        self.assertEqual(result["length"], 5)


class ImageProcessorTests(unittest.TestCase):
    @staticmethod
    def _image_upload(size=(120, 80), filename="photo.png"):
        stream = io.BytesIO()
        Image.new("RGB", size, "white").save(stream, "PNG")
        stream.seek(0)
        return FileStorage(stream=stream, filename=filename, content_type="image/png")

    def test_valid_image_is_converted_to_bounded_webp(self):
        with tempfile.TemporaryDirectory() as folder:
            filename = _save_image_as_webp(self._image_upload(), folder, (64, 64))
            path = os.path.join(folder, filename)
            self.assertTrue(filename.endswith(".webp"))
            self.assertTrue(os.path.isfile(path))
            with Image.open(path) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertLessEqual(image.width, 64)
                self.assertLessEqual(image.height, 64)

    def test_missing_or_invalid_image_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                _save_image_as_webp(None, folder, (64, 64))
            invalid = FileStorage(stream=io.BytesIO(b"not-an-image"), filename="bad.jpg")
            with self.assertRaises(ValueError):
                _save_image_as_webp(invalid, folder, (64, 64))

    def test_generated_article_preview_is_valid_webp(self):
        with tempfile.TemporaryDirectory() as folder, patch(
            "utils.image_processor.config.UPLOAD_FOLDER", folder
        ):
            filename = generate_article_preview("Очень длинный исторический материал о приходе")
            path = os.path.join(folder, filename)
            with Image.open(path) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertEqual(image.size, (1600, 900))


class SeoHelperTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            PUBLIC_BASE_URL="https://example.test/",
            CANONICAL_HOST_REDIRECT_ENABLED=True,
        )
        self.app.add_url_rule(
            "/<category_slug>/<article_slug>",
            endpoint="public.article_detail_with_category",
            view_func=lambda category_slug, article_slug: "ok",
        )
        self.app.add_url_rule(
            "/article/<article_slug>",
            endpoint="public.article_detail",
            view_func=lambda article_slug: "ok",
        )
        self.app.add_url_rule("/about", endpoint="public.about", view_func=lambda: "ok")

    def test_absolute_urls_use_configured_origin_not_request_host(self):
        with self.app.test_request_context("/about", base_url="http://www.other.test"):
            self.assertEqual(public_base_url(), "https://example.test")
            self.assertEqual(public_url_for("public.about"), "https://example.test/about")
            self.assertEqual(canonical_request_url(), "https://example.test/about")

    def test_article_path_prefers_category_and_falls_back_without_it(self):
        categorized = SimpleNamespace(slug="ivan", category=SimpleNamespace(slug="people"))
        orphan = SimpleNamespace(slug="ivan", category=None, category_slug=None)
        with self.app.test_request_context("/"):
            self.assertEqual(article_public_path(categorized), "/people/ivan")
            self.assertEqual(article_public_url(categorized), "https://example.test/people/ivan")
            self.assertEqual(article_public_path(orphan), "/article/ivan")

    def test_canonical_redirect_preserves_query_and_proxy_https(self):
        with self.app.test_request_context(
            "/about?page=2",
            base_url="http://www.example.test",
            headers={"X-Forwarded-Proto": "https"},
        ):
            self.assertEqual(canonical_redirect_target(), "https://example.test/about?page=2")
            self.assertTrue(request_is_effectively_secure())

    def test_canonical_redirect_can_be_disabled(self):
        self.app.config["CANONICAL_HOST_REDIRECT_ENABLED"] = False
        with self.app.test_request_context("/about", base_url="http://wrong.test"):
            self.assertIsNone(canonical_redirect_target())


if __name__ == "__main__":
    unittest.main()
