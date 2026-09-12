import unittest
from pathlib import Path


class AdminEditorWorkspaceTests(unittest.TestCase):
    def _read(self, path):
        return Path(path).read_text(encoding="utf-8")

    def test_editor_routes_enable_workspace_mode(self):
        base = self._read("templates/admin/^core/base.html")
        for endpoint in (
            "admin.articles_create",
            "admin.articles_edit",
            "admin.categories_create",
            "admin.categories_edit",
        ):
            self.assertIn(endpoint, base)
        self.assertIn("admin-layout--workspace", base)

    def test_workspace_is_loaded_after_shared_ui(self):
        styles = self._read("templates/admin/styles.css")
        self.assertIn('admin/^core/workspace.css', styles)
        self.assertGreater(
            styles.rfind('admin/^core/workspace.css'),
            styles.rfind('admin/^core/ui.css'),
        )

    def test_page_scroll_is_locked_but_quill_body_scrolls(self):
        workspace = self._read("templates/admin/^core/workspace.css")
        self.assertIn("height: 100dvh", workspace)
        self.assertIn("body.admin-layout--workspace", workspace)
        self.assertIn(".article-editor-page .article-content .ql-editor", workspace)
        self.assertIn("overflow-y: auto", workspace)
        self.assertIn("@media (max-height: 680px)", workspace)
        self.assertIn("@media (max-width: 720px)", workspace)


if __name__ == "__main__":
    unittest.main()
