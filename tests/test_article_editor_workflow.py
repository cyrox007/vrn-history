"""Regression checks for the tabbed editor, relation lookup and fallback cover."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import uuid

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]


class ArticleEditorWorkflowTests(unittest.TestCase):
    def test_editor_has_four_accessible_tabs_and_ajax_relation_select(self):
        template = (ROOT / "templates/admin/articles/form.html").read_text()
        self.assertEqual(template.count('role="tab"'), 4)
        self.assertEqual(template.count('role="tabpanel"'), 4)
        self.assertIn("admin.articles_relation_search", template)
        self.assertIn("minimumInputLength: 1", template)
        self.assertNotIn("research.article_choices", template)

    def test_relation_search_is_paginated_and_registered(self):
        view = (ROOT / "views/dashboard/articles/views.py").read_text()
        router = (ROOT / "views/dashboard/articles/router.py").read_text()
        self.assertIn("class ArticleRelationSearchDashboardView", view)
        self.assertIn(".limit(page_size + 1)", view)
        self.assertIn("admin.articles_relation_search", router)

    def test_generated_preview_is_valid_webp(self):
        source = ROOT / "utils/image_processor.py"
        tree = ast.parse(source.read_text())
        names = {
            "_atomic_save_webp", "preview_image_path", "_preview_font",
            "_wrap_preview_title", "generate_article_preview",
        }
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in names
        ]
        with tempfile.TemporaryDirectory() as folder:
            scope = {
                "os": os,
                "uuid": uuid,
                "Path": Path,
                "Image": Image,
                "ImageDraw": ImageDraw,
                "ImageFont": ImageFont,
                "config": SimpleNamespace(UPLOAD_FOLDER=folder),
            }
            exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), scope)
            filename = scope["generate_article_preview"](
                "Священнослужители Воронежской епархии в начале XX века"
            )
            destination = Path(folder) / filename
            self.assertTrue(destination.exists())
            with Image.open(destination) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertEqual(image.size, (1600, 900))


if __name__ == "__main__":
    unittest.main()
