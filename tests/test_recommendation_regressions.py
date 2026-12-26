import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import joblib
from celery.exceptions import Retry
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from celery_app import celery_app
from components.models.article import Article
from components.models.category import Category
from database import Base
from services.recommendation_service import ArticleRecommendationModel
from tasks import recommendations as training_tasks
from utils import recommendations
from views.public.article.views import ArticleDetail


class RecommendationRegressionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.model_path = Path(self.directory.name) / "recommendation_model.joblib"
        self.engine = create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.session = self.session_factory()
        self.addCleanup(self.session.close)
        self.session.add_all([
            Category(id=1, name="Храмы", slug="temples"),
            Category(id=2, name="Музеи", slug="museums"),
        ])
        for item_id, category_id, status, text in [
            (1, 1, "published", "епархия храм священник"),
            (2, 1, "published", "епархия храм пастырь"),
            (3, 2, "published", "музей архив рукопись"),
            (4, 1, "draft", "епархия храм черновик"),
            (5, 1, "deleted", "епархия храм удалённый"),
            (6, None, "published", "музей архив документ"),
        ]:
            self.session.add(Article(
                id=item_id, title=text, content=text, slug=f"article-{item_id}",
                category_id=category_id, status=status,
                created_at=datetime(2026, 1, item_id),
                updated_at=datetime(2026, 1, item_id),
            ))
        self.session.commit()
        for patcher in [
            patch.object(recommendations, "recommendation_model", self.new_model()),
            patch.object(recommendations, "_model_file_signature", None),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def new_model(self):
        return ArticleRecommendationModel(str(self.model_path))

    def publish_model(self):
        model = self.new_model()
        articles = self.session.query(Article).filter_by(status="published").all()
        self.assertTrue(model.fit(articles))
        self.assertTrue(model.save())
        return model

    def read_recommendations(self, article_id=1, top_n=3):
        # A fallback can catch exceptions, so explicitly check both call counts.
        with (
            patch.object(ArticleRecommendationModel, "fit") as fit,
            patch.object(ArticleRecommendationModel, "save") as save,
        ):
            result = recommendations.get_article_recommendations(
                self.session, article_id, top_n=top_n,
            )
        fit.assert_not_called()
        save.assert_not_called()
        return [article.id for article in result]

    def test_missing_model_uses_published_category_fallback_without_training(self):
        self.assertEqual(self.read_recommendations(), [2, 3])
        self.assertFalse(self.model_path.exists())

    def test_tag_fallback_precedes_broad_category_and_excludes_withdrawn(self):
        from components.models.tags import Tag
        shared=Tag(name="Общая тема",slug="common-theme")
        self.session.add(shared)
        rows=[self.session.get(Article,aid) for aid in [1,3,4,5]]
        for row in rows:
            row.tags.append(shared)
        self.session.commit()
        self.assertEqual(self.read_recommendations(),[3,2])
        self.session.get(Article,3).status="draft";self.session.commit()
        self.assertEqual(self.read_recommendations(),[2])

    def test_full_real_model_also_considers_editorial_tags(self):
        from components.models.tags import Tag
        shared = Tag(name="Общая тема", slug="full-model-theme")
        other = Tag(name="Дополнительная тема", slug="other-theme")
        self.session.add_all([shared, other])
        for item_id in range(7, 11):
            self.session.add(Article(
                id=item_id, title="епархия храм пастырь", content="епархия храм пастырь",
                slug=f"model-candidate-{item_id}", category_id=1, status="published",
            ))
        # Article 3 is editorially related but textually unrelated. Article 2
        # has both signals; hidden/categoryless records must not surface.
        by_id = {i: self.session.get(Article, i) for i in (1, 2, 3, 4, 5, 6)}
        for row in by_id.values():
            row.tags.append(shared)
        for item_id in (1, 3):
            by_id[item_id].tags.append(other)
        self.session.commit()
        model = self.publish_model()
        ml_ids = model.get_similar_articles(1, top_n=15)
        self.assertEqual(len(ml_ids), 5)
        self.assertNotIn(3, ml_ids)

        actual = self.read_recommendations(top_n=5)
        self.assertEqual(len(actual), 5)
        self.assertEqual(len(set(actual)), 5)
        self.assertIn(3, actual)
        self.assertEqual(actual[0], 2)  # independently supported by both signals
        self.assertEqual([i for i in actual if i not in (2, 3)],
                         [i for i in ml_ids if i != 2][:3])
        self.assertTrue(set(actual).isdisjoint({1, 4, 5, 6}))
        self.assertEqual(actual, self.read_recommendations(top_n=5))

        # Stale tag/ML records never bypass live publication validation.
        self.session.get(Article, 3).status = "draft"
        self.session.get(Article, 2).status = "draft"
        self.session.commit()
        self.assertEqual(self.read_recommendations(top_n=5),
                         [i for i in ml_ids if i != 2])

    def test_ranked_candidate_queries_are_capped(self):
        from components.models.tags import Tag
        from sqlalchemy import event
        shared = Tag(name="Общая тема", slug="bounded-theme")
        source = self.session.get(Article, 1)
        source.tags.append(shared)
        for item_id in range(10, 90):
            # Two vocabularies keep shared terms below the real TF-IDF max_df.
            words = "епархия пастырь" if item_id % 2 else "храм служитель"
            row = Article(id=item_id, title=words,
                          content=words, slug=f"bounded-{item_id}",
                          category_id=1, status="published")
            row.tags.append(shared)
            self.session.add(row)
        self.session.commit()
        self.publish_model()
        statements = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append((statement, parameters))

        event.listen(self.engine, "before_cursor_execute", capture)
        try:
            actual = self.read_recommendations(top_n=500)
        finally:
            event.remove(self.engine, "before_cursor_execute", capture)
        self.assertEqual(len(actual), 20)
        self.assertEqual(len(set(actual)), 20)
        tag_queries = [(stmt, params) for stmt, params in statements
                       if "GROUP BY shared.article_id" in stmt]
        self.assertEqual(len(tag_queries), 1)
        self.assertIn("LIMIT ?", tag_queries[0][0])
        self.assertEqual(tag_queries[0][1][-2:], (60, 0))
        candidate_loads = [params for stmt, params in statements
                           if "articles.id IN (" in stmt]
        self.assertEqual(len(candidate_loads), 2)
        self.assertTrue(all(len(params) <= 62 for params in candidate_loads))
        self.assertEqual(len(statements), 4)

    def test_article_request_uses_database_fallback_without_training(self):
        app = Flask(__name__)
        app.add_url_rule(
            "/<category_slug>/<article_slug>",
            endpoint="public.article_detail_with_category",
        )
        with (
            app.test_request_context("/temples/article-1"),
            patch("components.decorators.db.db_session", self.session),
            patch("views.public.article.views.get_public_category_tree", return_value=[]),
            patch("views.public.article.views.render_template", return_value="rendered") as render,
            patch.object(ArticleRecommendationModel, "fit") as fit,
            patch.object(ArticleRecommendationModel, "save") as save,
        ):
            result = ArticleDetail().dispatch_request(
                category_slug="temples", article_slug="article-1",
            )
        self.assertEqual(result, "rendered")
        self.assertEqual([a.id for a in render.call_args.kwargs["recommendations"]], [2, 3])
        fit.assert_not_called()
        save.assert_not_called()

    def test_old_model_is_read_without_retraining_or_rewriting(self):
        model = self.publish_model()
        model.last_updated = datetime(2000, 1, 1)
        model.save()
        original = self.model_path.read_bytes()
        self.assertEqual(self.read_recommendations(top_n=1), [2])
        self.assertEqual(self.model_path.read_bytes(), original)

    def test_new_article_not_in_model_uses_fallback_without_training(self):
        self.publish_model()
        self.session.add(Article(
            id=7, title="Новая статья", content="епархия храм", slug="new",
            category_id=1, status="published",
        ))
        self.session.commit()
        self.assertEqual(self.read_recommendations(7, top_n=2), [2, 1])

    def test_corrupt_file_is_read_once_then_recovers_after_worker_replacement(self):
        self.model_path.write_bytes(b"invalid joblib payload")
        with (
            patch("services.recommendation_service.joblib.load", wraps=joblib.load) as load,
            self.assertLogs("services.recommendation_service", level="ERROR"),
        ):
            self.assertEqual(self.read_recommendations(), [2, 3])
            self.assertEqual(self.read_recommendations(), [2, 3])
        self.assertEqual(load.call_count, 1)
        self.publish_model()
        self.assertEqual(self.read_recommendations(top_n=1), [2])
        self.assertIsNotNone(recommendations._ensure_model())

    def test_valid_file_is_loaded_once_until_it_changes(self):
        self.publish_model()
        with patch("services.recommendation_service.joblib.load", wraps=joblib.load) as load:
            self.assertEqual(self.read_recommendations(top_n=1), [2])
            self.assertEqual(self.read_recommendations(top_n=1), [2])
        self.assertEqual(load.call_count, 1)

    def test_atomic_replacement_reloads_without_mutating_active_snapshot(self):
        self.publish_model()
        previous = recommendations._ensure_model()
        old_stat = self.model_path.stat()
        self.session.get(Article, 2).status = "draft"
        self.session.add(Article(
            id=7, title="епархия храм", content="епархия храм", slug="new",
            category_id=1, status="published",
        ))
        self.session.commit()
        self.publish_model()
        os.utime(self.model_path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

        self.assertEqual(self.read_recommendations(top_n=1), [7])
        current = recommendations._ensure_model()
        self.assertIsNot(current, previous)
        self.assertIn(2, previous.article_ids)
        self.assertNotIn(7, previous.article_ids)
        self.assertIn(7, current.article_ids)

    def test_missing_or_corrupt_replacement_uses_fallback_even_after_loading(self):
        for failure in ("missing", "corrupt"):
            with self.subTest(failure=failure):
                self.publish_model()
                self.assertIsNotNone(recommendations._ensure_model())
                if failure == "missing":
                    self.model_path.unlink()
                    self.assertEqual(self.read_recommendations(), [2, 3])
                else:
                    self.model_path.write_bytes(b"broken replacement")
                    with self.assertLogs("services.recommendation_service", level="ERROR"):
                        self.assertEqual(self.read_recommendations(), [2, 3])
                self.assertIsNone(recommendations._ensure_model())

    def test_invalid_payload_does_not_partially_modify_a_loaded_model(self):
        self.publish_model()
        model = self.new_model()
        self.assertTrue(model.load())
        previous_matrix = model.tfidf_matrix
        previous_ids = model.article_ids
        original = joblib.load(self.model_path)
        for key, invalid in [
            ("article_ids", [1]),
            ("article_data", {}),
            ("tfidf_matrix", None),
        ]:
            with self.subTest(key=key):
                joblib.dump({**original, key: invalid}, self.model_path)
                with self.assertLogs("services.recommendation_service", level="ERROR"):
                    self.assertFalse(model.load())
                self.assertIs(model.tfidf_matrix, previous_matrix)
                self.assertIs(model.article_ids, previous_ids)
                self.assertTrue(model.is_trained)

    def test_rank_order_and_live_publication_filters_are_preserved(self):
        model = Mock()
        model.get_similar_articles.return_value = [5, 3, 2, 3, 4, 6, 1, 999]
        with patch.object(recommendations, "_ensure_model", return_value=model):
            self.assertEqual(self.read_recommendations(top_n=2), [3, 2])

    def test_unpublished_articles_in_an_old_model_are_excluded(self):
        self.publish_model()
        self.session.get(Article, 2).status = "draft"
        self.session.commit()
        self.assertEqual(self.read_recommendations(), [3])

    def test_zero_similarity_is_left_to_database_fallback(self):
        model = self.publish_model()
        self.assertEqual(model.get_similar_articles(1, top_n=5), [2])

    def test_unpublished_or_missing_source_and_zero_limit_return_nothing(self):
        for article_id, top_n in [(4, 5), (5, 5), (999, 5), (1, 0)]:
            with self.subTest(article_id=article_id, top_n=top_n):
                self.assertEqual(self.read_recommendations(article_id, top_n), [])

    def test_worker_trains_only_published_articles_and_saves_a_readable_model(self):
        model = self.new_model()
        with (
            patch.object(training_tasks, "SessionFactory", self.session_factory),
            patch.object(training_tasks, "ArticleRecommendationModel", return_value=model),
            patch.object(model, "fit", wraps=model.fit) as fit,
        ):
            training_tasks.retrain_recommendation_model.run()
        self.assertEqual([a.id for a in fit.call_args.args[0]], [1, 2, 3, 6])
        self.assertEqual(self.read_recommendations(top_n=1), [2])

    def test_failed_save_keeps_previous_file_and_cleans_temporary_file(self):
        model = self.publish_model()
        original = self.model_path.read_bytes()
        with patch("services.recommendation_service.joblib.dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                model.save()
        self.assertEqual(self.model_path.read_bytes(), original)
        self.assertEqual(list(self.model_path.parent.iterdir()), [self.model_path])

    def test_worker_failure_logs_and_retries_without_replacing_previous_file(self):
        self.publish_model()
        original = self.model_path.read_bytes()
        failure = RuntimeError("training failed")
        session = Mock(wraps=self.session_factory())
        task = training_tasks.retrain_recommendation_model
        with (
            patch.object(training_tasks, "SessionFactory", return_value=session),
            patch.object(ArticleRecommendationModel, "fit", side_effect=failure),
            patch.object(task, "retry", side_effect=Retry()) as retry,
            self.assertLogs(training_tasks.logger, level="ERROR"),
        ):
            with self.assertRaises(Retry):
                task.run()
        retry.assert_called_once_with(exc=failure, countdown=60, max_retries=3)
        session.rollback.assert_called_once()
        session.close.assert_called_once()
        self.assertEqual(self.model_path.read_bytes(), original)

    def test_beat_still_schedules_the_registered_worker_task_every_six_hours(self):
        entry = celery_app.conf.beat_schedule["retrain-recommendation-model-every-6-hours"]
        self.assertEqual(entry["task"], training_tasks.retrain_recommendation_model.name)
        self.assertIn(entry["task"], celery_app.tasks)
        self.assertEqual(entry["schedule"].hour, {0, 6, 12, 18})
        self.assertEqual(entry["schedule"].minute, {0})


if __name__ == "__main__":
    unittest.main()
