import unittest
from pathlib import Path


class AdminFormContrastTests(unittest.TestCase):
    def _read(self, path):
        return Path(path).read_text(encoding="utf-8")

    def test_form_comfort_layer_loads_after_global_palette(self):
        styles = self._read("templates/admin/styles.css")

        self.assertIn('admin/^core/comfort-palette.css', styles)
        self.assertIn('admin/^core/form-comfort-fix.css', styles)
        self.assertGreater(
            styles.rfind('admin/^core/form-comfort-fix.css'),
            styles.rfind('admin/^core/comfort-palette.css'),
        )

    def test_admin_fields_do_not_return_to_bright_white(self):
        source = self._read("templates/admin/^core/form-comfort-fix.css")

        self.assertIn("--admin-surface-input: #eceae4", source)
        self.assertIn("--admin-surface-focus: #f5f2ec", source)
        self.assertIn('input[type="number"]', source)
        self.assertIn('input[type="date"]', source)
        self.assertIn('input[type="url"]', source)
        self.assertIn("select,", source)
        self.assertIn("textarea", source)
        self.assertIn(".select2-container--default", source)
        self.assertIn(".ql-container.ql-snow", source)
        self.assertIn("input:-webkit-autofill", source)
        self.assertNotIn("background-color: #fff", source)
        self.assertNotIn("!important", source)


if __name__ == "__main__":
    unittest.main()
