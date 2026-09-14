from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class HistoricalMapHelpTests(unittest.TestCase):
    def test_editor_help_is_present(self):
        template = (ROOT / "templates/admin/settings/historical_map.html").read_text(encoding="utf-8")
        for text in (
            "Как добавить объект на карту",
            "Как выбрать точность",
            "Точная точка",
            "Приблизительно",
            "В пределах населённого пункта",
            "Только район / область",
            "Как удалить точку",
        ):
            self.assertIn(text, template)
        self.assertGreaterEqual(template.count("historical-map-field-help"), 4)


if __name__ == "__main__":
    unittest.main()
