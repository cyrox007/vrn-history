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
        self.assertIn('admin/^core/article-workspace-fix.css', styles)
        self.assertGreater(
            styles.rfind('admin/^core/article-workspace-fix.css'),
            styles.rfind('admin/^core/workspace-responsive.css'),
        )

    def test_page_scroll_is_locked_but_quill_body_scrolls(self):
        workspace = self._read("templates/admin/^core/workspace.css")
        self.assertIn("height: 100dvh", workspace)
        self.assertIn("body.admin-layout--workspace", workspace)
        self.assertIn(".article-editor-page .article-content .ql-editor", workspace)
        self.assertIn("overflow-y: auto", workspace)
        self.assertIn("@media (max-height: 680px)", workspace)
        self.assertIn("@media (max-width: 720px)", workspace)

    def test_article_fields_keep_single_wide_sidebar_column(self):
        workspace = self._read("templates/admin/^core/workspace.css")
        self.assertIn("grid-template-columns: minmax(0, 1fr) clamp(360px, 32vw, 520px)", workspace)
        self.assertIn(".article-editor-page .article-sidebar", workspace)
        self.assertIn("flex-direction: column", workspace)
        self.assertIn("overflow-y: auto", workspace)

    def test_critical_article_fields_are_rendered_before_secondary_fields(self):
        form = self._read("templates/admin/articles/form.html")
        category_pos = form.index("name='category_id'")
        status_pos = form.index("name='status'")
        date_pos = form.index("name='commemoration_date'")
        type_pos = form.index("name='commemoration_type'")
        tags_pos = form.index("name='tags'")
        preview_pos = form.index("name='preview'")

        self.assertLess(category_pos, status_pos)
        self.assertLess(status_pos, date_pos)
        self.assertLess(date_pos, type_pos)
        self.assertLess(type_pos, tags_pos)
        self.assertLess(tags_pos, preview_pos)
        self.assertIn("Статус публикации", form)
        self.assertIn("Публикация и поминовение", form)

    def test_article_workspace_saves_height_without_narrowing_editor(self):
        fix = self._read("templates/admin/^core/article-workspace-fix.css")
        self.assertIn(".article-editor-page .admin-page__heading", fix)
        self.assertIn("display: none", fix)
        self.assertIn(".article-editor-page .article-sidebar__row", fix)
        self.assertIn("grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)", fix)
        self.assertIn("@media (max-height: 820px)", fix)

    def test_category_editor_uses_available_width(self):
        workspace = self._read("templates/admin/^core/workspace.css")
        self.assertIn(".category-page", workspace)
        self.assertIn("max-width: none", workspace)
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", workspace)

    def test_low_height_mode_hides_only_nonessential_preview_and_help(self):
        workspace = self._read("templates/admin/^core/workspace.css")
        self.assertIn("скрывается только превью, поле загрузки остаётся", workspace)
        self.assertNotIn(".article-editor-page .article-sidebar .text-input {\n\t\tdisplay: none", workspace)
        self.assertNotIn(".article-editor-page .article-sidebar .select-input {\n\t\tdisplay: none", workspace)


if __name__ == "__main__":
    unittest.main()
