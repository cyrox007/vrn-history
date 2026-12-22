import inspect
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article
from database import Base
from scripts import backfill_research_suggestions as backfill
from scripts import repair_article_previews as repair_previews
from setting import config, project_path
from utils.image_processor import preview_image_is_valid


class MaintenanceScriptTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _seed_articles(self, count):
        db = self.Session()
        try:
            db.add_all([
                Article(
                    title=f"Статья {index}",
                    content=f"<p>Родился в {1800 + (index % 200)} году.</p>",
                    slug=f"article-{index}",
                    status="published",
                )
                for index in range(1, count + 1)
            ])
            db.commit()
        finally:
            db.close()

    def test_backfill_uses_finite_keyset_pages_and_survives_batch_commits(self):
        self._seed_articles(205)
        self.assertNotIn("yield_per", inspect.getsource(backfill.run))
        self.assertIn("Article.id > after_id", inspect.getsource(backfill._load_batch))

        with patch.object(backfill, "SessionFactory", self.Session), patch.object(
            backfill, "persist_article_suggestions", side_effect=lambda db, article, **kwargs: []
        ):
            scanned, suggestions = backfill.run(batch_size=100, dry_run=False)

        self.assertEqual(scanned, 205)
        self.assertEqual(suggestions, 0)

    def test_repair_preview_replaces_missing_file_with_valid_generated_cover(self):
        self._seed_articles(1)
        db = self.Session()
        try:
            article = db.query(Article).one()
            article.preview_image = "missing-cover.webp"
            article_id = article.id
            db.commit()
        finally:
            db.close()

        with tempfile.TemporaryDirectory() as folder, patch.object(
            config, "UPLOAD_FOLDER", folder
        ), patch.object(repair_previews, "SessionFactory", self.Session):
            checked, broken, repaired = repair_previews.run(batch_size=100)
            self.assertEqual((checked, broken, repaired), (1, 1, 1))

            db = self.Session()
            try:
                filename = db.get(Article, article_id).preview_image
            finally:
                db.close()
            self.assertNotEqual(filename, "missing-cover.webp")
            self.assertTrue(preview_image_is_valid(filename))
            self.assertTrue(os.path.isfile(os.path.join(folder, filename)))

    def test_project_relative_media_path_does_not_depend_on_process_cwd(self):
        base = os.path.abspath("/srv/vrn-history")
        self.assertEqual(
            project_path("static/uploads/previews", base),
            os.path.join(base, "static", "uploads", "previews"),
        )
        self.assertEqual(
            project_path("/mnt/media/previews", base),
            "/mnt/media/previews",
        )


if __name__ == "__main__":
    unittest.main()
