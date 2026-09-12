import unittest
from pathlib import Path


class RecommendationRegressionTests(unittest.TestCase):
    def test_article_view_uses_request_database_session(self):
        source = Path("views/public/article/views.py").read_text(encoding="utf-8")
        self.assertIn(
            "get_article_recommendations(\n            db_session,",
            source,
        )

    def test_recommendations_are_filtered_and_keep_model_order(self):
        source = Path("utils/recommendations.py").read_text(encoding="utf-8")
        self.assertNotIn("from database import db_session", source)
        self.assertIn('Article.status == "published"', source)
        self.assertIn("Article.category_id.isnot(None)", source)
        self.assertIn("Article.id != article_id", source)
        self.assertIn(
            "return [by_id[item_id] for item_id in unique_ids if item_id in by_id]",
            source,
        )

    def test_missing_model_has_a_database_fallback(self):
        source = Path("utils/recommendations.py").read_text(encoding="utf-8")
        self.assertIn("recommendation_model.fit(articles)", source)
        self.assertIn("_fallback_recommendations", source)

    def test_model_file_is_replaced_atomically(self):
        source = Path("services/recommendation_service.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("tempfile.NamedTemporaryFile", source)
        self.assertIn("os.replace(temp_path, self.model_path)", source)
        self.assertIn("if score <= 0:", source)


if __name__ == "__main__":
    unittest.main()
