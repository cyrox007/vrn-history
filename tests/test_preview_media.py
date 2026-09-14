import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from setting import config


class PreviewMediaRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        cls.client = cls.app.test_client()

    def test_preview_is_served_from_configured_upload_folder(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "UPLOAD_FOLDER", folder):
            payload = b"generated-preview"
            Path(folder, "cover.webp").write_bytes(payload)

            response = self.client.get("/media/previews/cover.webp")
            try:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, payload)
                self.assertEqual(response.mimetype, "image/webp")
            finally:
                response.close()

            legacy = self.client.get("/static/uploads/previews/cover.webp")
            try:
                self.assertEqual(legacy.status_code, 200)
                self.assertEqual(legacy.data, payload)
                self.assertEqual(legacy.mimetype, "image/webp")
            finally:
                legacy.close()

    def test_missing_preview_returns_404(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "UPLOAD_FOLDER", folder):
            response = self.client.get("/media/previews/missing.webp")
            try:
                self.assertEqual(response.status_code, 404)
            finally:
                response.close()

    def test_public_templates_no_longer_point_article_covers_to_static(self):
        root = Path(__file__).resolve().parents[1]
        card = (root / "templates/public/^macros/article/index.html").read_text(encoding="utf-8")
        detail = (root / "templates/public/articles/detail.html").read_text(encoding="utf-8")

        self.assertIn("url_for('article_preview_media'", card)
        self.assertIn("public_url_for('article_preview_media'", detail)
        self.assertIn("url_for('article_preview_media'", detail)
        self.assertNotIn("uploads/previews/", card)
        self.assertNotIn("uploads/previews/", detail)

    def test_admin_preview_macro_rewrites_legacy_static_path(self):
        root = Path(__file__).resolve().parents[1]
        fields = (root / "templates/admin/^elements/UI/Fields/index.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("replace('/static/uploads/previews/', '/media/previews/')", fields)


if __name__ == "__main__":
    unittest.main()
