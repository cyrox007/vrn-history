import unittest
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article, Category, User
from components.models.article import ArticleView
from components.models.user import default_user_data
from database import Base


class ArticleViewRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()

        author = User(
            username="stats",
            email="stats@example.test",
            hash_password="unused",
            role="editor", user_data=default_user_data(),
        )
        category = Category(name="Статистика", slug="stats")
        self.first = Article(
            title="Первая",
            content="text",
            slug="first-stats",
            status="published",
            author=author,
            category=category,
        )
        self.second = Article(
            title="Вторая",
            content="text",
            slug="second-stats",
            status="published",
            author=author,
            category=category,
        )
        self.session.add_all([self.first, self.second])
        self.session.flush()

        today = datetime.utcnow().replace(minute=0, second=0, microsecond=0)
        self.session.add_all(
            [
                ArticleView(
                    article_id=self.first.id,
                    viewed_at=today.replace(hour=10),
                    duration_seconds=20,
                    scroll_depth=50,
                    device_type="desktop",
                ),
                ArticleView(
                    article_id=self.first.id,
                    viewed_at=today.replace(hour=10),
                    duration_seconds=40,
                    scroll_depth=90,
                    device_type="mobile",
                ),
                ArticleView(
                    article_id=self.second.id,
                    viewed_at=(today - timedelta(days=1)).replace(hour=18),
                    duration_seconds=10,
                    scroll_depth=20,
                    device_type="desktop",
                ),
                ArticleView(
                    article_id=self.second.id,
                    viewed_at=today - timedelta(days=30),
                    duration_seconds=999,
                    scroll_depth=100,
                    device_type="bot",
                ),
            ]
        )
        self.session.commit()

    def tearDown(self):
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_top_articles_and_engagement_aggregate_views(self):
        top = ArticleView.top_articles(self.session)
        self.assertEqual(top[0]["id"], self.first.id)
        self.assertEqual(top[0]["views"], 2)
        self.assertEqual(top[0]["avg_duration"], 30.0)
        self.assertEqual(top[0]["avg_scroll"], 70)

        engagement = ArticleView.engagement_stats(self.session, limit=1)
        self.assertEqual(len(engagement), 1)
        self.assertEqual(engagement[0]["title"], "Первая")
        self.assertEqual(engagement[0]["avg_duration"], 30)

    def test_device_stats_ignore_unknown_types_and_compute_percentages(self):
        result = ArticleView.device_stats(self.session)
        self.assertEqual(result["total"], 3)
        self.assertEqual([item["type"] for item in result["data"]], ["desktop", "mobile"])
        self.assertEqual(result["data"][0]["count"], 2)
        self.assertAlmostEqual(result["data"][0]["percent"], 66.7, places=1)
        self.assertAlmostEqual(result["data"][1]["percent"], 33.3, places=1)

    def test_daily_views_fills_missing_days_and_excludes_old_rows(self):
        result = ArticleView.daily_views(self.session, days=7)
        self.assertEqual(len(result["views"]), 7)
        self.assertEqual(sum(result["views"]), 3)
        self.assertEqual(result["views"][-1], 2)
        self.assertEqual(result["views"][-2], 1)
        self.assertEqual(result["max_views"], 2)
        self.assertTrue(result["y_ticks"])

    def test_hourly_activity_always_returns_24_buckets(self):
        hours = ArticleView.hourly_activity(self.session, days=7)
        self.assertEqual(len(hours), 24)
        self.assertEqual(hours[10], 2)
        self.assertEqual(hours[18], 1)
        self.assertEqual(sum(hours), 3)

    def test_empty_statistics_have_stable_shapes(self):
        self.session.query(ArticleView).delete()
        self.session.commit()
        self.assertEqual(ArticleView.device_stats(self.session), {"data": [], "total": 0})
        daily = ArticleView.daily_views(self.session, days=3)
        self.assertEqual(daily["views"], [0, 0, 0])
        self.assertEqual(daily["y_ticks"], [0])
        self.assertEqual(ArticleView.hourly_activity(self.session, days=3), [0] * 24)


if __name__ == "__main__":
    unittest.main()
