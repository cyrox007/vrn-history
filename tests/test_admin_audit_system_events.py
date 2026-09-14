import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdminAuditSystemEventTests(unittest.TestCase):
    def test_reindex_records_completion_and_failure(self):
        source = (ROOT / "views/dashboard/settings/views.py").read_text(encoding="utf-8")
        self.assertIn('action="search.reindex.complete"', source)
        self.assertIn('action="search.reindex.error"', source)
        self.assertIn('published_articles', source)

    def test_recommendation_worker_records_system_result(self):
        source = (ROOT / "tasks/recommendations.py").read_text(encoding="utf-8")
        self.assertIn('username="system"', source)
        self.assertIn('action="system.recommendations.retrain"', source)
        self.assertIn('action="system.recommendations.error"', source)


if __name__ == "__main__":
    unittest.main()
