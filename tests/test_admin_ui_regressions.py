import unittest
from pathlib import Path


class AdminUiRegressionTests(unittest.TestCase):
    def _read(self, path):
        return Path(path).read_text(encoding="utf-8")

    def test_admin_bundle_loads_shared_ui_last(self):
        source = self._read("templates/admin/styles.css")
        self.assertIn('admin/^elements/UI/Buttons/style.css', source)
        self.assertIn('admin/settings/style.css', source)
        self.assertIn('admin/^core/ui.css', source)
        self.assertIn('admin/^core/utilities.css', source)
        self.assertGreater(source.rfind('admin/^core/ui.css'), source.find('admin/users/style.css'))

    def test_comfort_palette_is_global_without_theme_switching(self):
        styles = self._read("templates/admin/styles.css")
        palette = self._read("templates/admin/^core/comfort-palette.css")

        self.assertIn('admin/^core/comfort-palette.css', styles)
        self.assertGreater(
            styles.rfind('admin/^core/comfort-palette.css'),
            styles.rfind('admin/^core/article-workspace-fix.css'),
        )
        self.assertIn("--admin-page-bg: #e7e6e1", palette)
        self.assertIn("--admin-surface: #f4f2ed", palette)
        self.assertIn("--color-primary: #c74761", palette)
        self.assertIn(".article-content .ql-toolbar.ql-snow", palette)
        self.assertIn(".article-content .ql-container.ql-snow", palette)
        self.assertIn(".flashes .flash.flash-success", palette)
        self.assertIn(".flashes .flash.flash-error", palette)
        self.assertIn(".admin-callout:not(.admin-callout--warning)", palette)
        self.assertIn(".admin-callout--warning", palette)
        self.assertIn(".admin-callout--danger", palette)
        self.assertIn(".admin-table tbody tr:hover", palette)
        self.assertIn(".modal__header", palette)
        self.assertIn(".analytics-kpi", palette)
        self.assertIn(".btn:not(.btn-primary)", palette)
        self.assertNotIn("!important", palette)
        self.assertNotIn("prefers-color-scheme", palette)
        self.assertNotIn("data-theme", palette)
        self.assertNotIn("localStorage", palette)

    def test_sidebar_keeps_sections_active_on_edit_screens(self):
        source = self._read("templates/admin/^shared/sidebar/index.html")
        self.assertIn("'admin.articles_edit'", source)
        self.assertIn("'admin.categories_edit'", source)
        self.assertIn("'admin.user_edit'", source)
        self.assertIn("current_user.is_admin", source)
        self.assertIn('aria-current="page"', source)

    def test_base_layout_keeps_errors_visible_and_has_skip_link(self):
        source = self._read("templates/admin/^core/base.html")
        self.assertIn('class="skip-link"', source)
        self.assertIn('id="admin-main"', source)
        self.assertIn("category not in ['error', 'danger']", source)
        self.assertNotIn("font-awesome/6.5.0/css/all.min.css ", source)

    def test_users_page_exposes_existing_pagination_password_and_file_upload(self):
        view_source = self._read("views/dashboard/users/views.py")
        list_source = self._read("templates/admin/users/index.html")
        edit_source = self._read("templates/admin/users/edit.html")

        self.assertIn("page=page", view_source)
        self.assertIn("per_page=per_page", view_source)
        self.assertIn("form = ProfileForm()", view_source)
        self.assertNotIn("ProfileForm(request.form)", view_source)
        self.assertIn('enctype="multipart/form-data"', edit_source)
        self.assertIn('class="admin-pagination"', list_source)
        self.assertIn("admin.user_change_password", edit_source)
        self.assertIn("password_form.hidden_tag()", edit_source)

    def test_category_edit_does_not_autorewrite_existing_slug(self):
        source = self._read("templates/admin/categories/form.html")
        self.assertIn("editingExistingCategory", source)
        self.assertIn("slugInput.dataset.locked = 'true'", source)
        self.assertIn("if (slugInput.dataset.locked) return", source)

    def test_article_editor_targets_its_own_form_and_preserves_current_slug(self):
        source = self._read("templates/admin/articles/form.html")
        self.assertIn('id="article-editor-form"', source)
        self.assertIn("getElementById('article-editor-form')", source)
        self.assertNotIn("document.querySelector('form').addEventListener", source)
        self.assertIn("if (originalSlug) slugInput.dataset.locked = 'true'", source)
        self.assertIn("slug === originalSlug", source)
        self.assertNotIn("confirm(`Слаг", source)

    def test_article_list_has_real_deleted_status_and_empty_state(self):
        source = self._read("templates/admin/articles/list.html")
        self.assertIn("'deleted': 'Удалено'", source)
        self.assertIn('class="admin-empty catalog-empty"', source)
        self.assertIn("item.data.status != 'deleted'", source)

    def test_catalog_titles_stay_inside_mobile_cards(self):
        styles = self._read("templates/admin/articles/style.css")
        mobile = styles.split("@media (max-width: 640px)", 1)[1]

        self.assertIn(".catalog-item__name {", styles)
        self.assertIn("display: block;", styles)
        self.assertIn(".catalog-item__content {", mobile)
        self.assertIn("width: 100%;", mobile)
        self.assertIn(".catalog-item__name {", mobile)
        self.assertIn("white-space: normal;", mobile)
        self.assertIn("overflow-wrap: anywhere;", mobile)

    def test_catalog_distinguishes_article_and_section_actions(self):
        catalog = self._read("templates/admin/articles/list.html")
        section_form = self._read("templates/admin/categories/form.html")
        article_form = self._read("templates/admin/articles/form.html")
        article_views = self._read("views/dashboard/articles/views.py")

        self.assertIn("Настроить раздел", catalog)
        self.assertIn("Редактировать статью", catalog)
        self.assertIn("admin.categories_edit", catalog)
        self.assertIn("admin.articles_edit", catalog)
        self.assertNotIn("<span>Изменить</span>", catalog)

        self.assertIn("Редактирование раздела", section_form)
        self.assertNotIn("Редактирование категории", section_form)
        self.assertIn("Сохранить статью", article_form)
        self.assertIn("Создать статью", article_form)
        self.assertIn("label='Раздел статьи'", article_form)
        self.assertIn("Без раздела", article_views)

    def test_reindex_screen_has_no_fake_stop_button_or_alerts(self):
        source = self._read("templates/admin/settings/reindex.html")
        self.assertNotIn('id="stop-reindex"', source)
        self.assertNotIn("alert(", source)
        self.assertIn("initialProgress", source)
        self.assertIn("initialProgress.status === 'running'", source)
        self.assertIn("response.status === 409", source)

    def test_modals_are_keyboard_accessible(self):
        source = self._read("templates/admin/^elements/modals/index.html")
        self.assertIn('role="dialog"', source)
        self.assertIn('aria-modal="true"', source)
        self.assertIn('aria-label="Закрыть окно"', source)
        self.assertIn("event.key !== 'Escape'", source)
        self.assertIn("modalTrigger.focus()", source)

    def test_auth_pages_do_not_render_duplicate_flash_blocks(self):
        login = self._read("templates/admin/auth/login.html")
        register = self._read("templates/admin/auth/register.html")
        self.assertNotIn("get_flashed_messages", login)
        self.assertNotIn("get_flashed_messages", register)


if __name__ == "__main__":
    unittest.main()
