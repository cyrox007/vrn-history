"""Compile every server-rendered template without starting the application."""
from pathlib import Path
import unittest

from jinja2 import Environment, TemplateSyntaxError


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_SUFFIXES = {".html", ".xml", ".css", ".js"}


class TemplateSyntaxTests(unittest.TestCase):
    def test_all_jinja_templates_parse(self):
        environment = Environment()
        templates = sorted(
            path for path in (ROOT / "templates").rglob("*")
            if path.is_file() and path.suffix.lower() in TEMPLATE_SUFFIXES
        )
        self.assertTrue(templates, "В каталоге templates не найдены шаблоны")

        failures = []
        for template in templates:
            try:
                environment.parse(template.read_text(encoding="utf-8"))
            except (TemplateSyntaxError, UnicodeDecodeError) as exc:
                failures.append(f"{template.relative_to(ROOT)}: {exc}")

        self.assertFalse(
            failures,
            "Ошибки синтаксиса Jinja:\n" + "\n".join(failures),
        )


if __name__ == "__main__":
    unittest.main()
