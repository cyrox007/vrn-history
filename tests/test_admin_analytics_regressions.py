import unittest
from datetime import date
from pathlib import Path

from views.dashboard.home.views import _build_analytics_summary


class AnalyticsSummaryTests(unittest.TestCase):
    def test_summary_uses_one_consistent_seven_day_period(self):
        daily = {
            "views": [2, 4, 1, 8, 3, 0, 2],
            "dates": [date(2026, 9, day) for day in range(6, 13)],
        }
        hourly = [0] * 24
        hourly[18] = 11

        summary = _build_analytics_summary(daily, hourly)

        self.assertEqual(summary["total_views"], 20)
        self.assertEqual(summary["average_daily_views"], 2.9)
        self.assertEqual(summary["best_day_label"], "09.09")
        self.assertEqual(summary["best_day_views"], 8)
        self.assertEqual(summary["peak_hour"], 18)
        self.assertEqual(summary["peak_hour_views"], 11)
        self.assertEqual(summary["period_label"], "06.09–12.09.2026")


class AnalyticsTemplateTests(unittest.TestCase):
    def test_dashboard_separates_content_health_and_audience_analytics(self):
        source = Path("templates/admin/home/dashboard.html").read_text(encoding="utf-8")

        self.assertIn("Что требует внимания", source)
        self.assertIn("Посещаемость и вовлечённость", source)
        self.assertIn('role="tablist"', source)
        self.assertIn('aria-selected="true"', source)
        self.assertIn("data-tab-target", source)
        self.assertIn("window.location.hash", source)

    def test_stats_widgets_have_empty_states_and_period_context(self):
        root = Path("templates/admin/^elements/stats")
        names = (
            "top_articles.html",
            "device_stats.html",
            "daily_views.html",
            "heatmap_hourly.html",
            "engagement_stats.html",
        )
        for name in names:
            source = (root / name).read_text(encoding="utf-8")
            self.assertIn("stat-panel", source, name)
            self.assertIn("analytics-empty", source, name)
            self.assertIn("stat-period", source, name)
            self.assertNotIn("<style>", source, name)

    def test_daily_and_hourly_periods_start_at_midnight(self):
        source = Path("components/models/article.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            source.count("hour=0, minute=0, second=0, microsecond=0"),
            2,
        )

    def test_engagement_rows_can_open_the_article(self):
        template = Path(
            "templates/admin/^elements/stats/engagement_stats.html"
        ).read_text(encoding="utf-8")
        model = Path("components/models/article.py").read_text(encoding="utf-8")

        self.assertIn("article_id=item.id", template)
        self.assertIn("'id': r.id", model)
        self.assertIn("'views': r.views", model)


if __name__ == "__main__":
    unittest.main()
