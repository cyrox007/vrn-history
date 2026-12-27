"""Actual isolated PostgreSQL + Redis privacy analytics integration."""
import os
from datetime import datetime, timedelta
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select
from app import create_app
from components.models import Article
from components.models.article import ArticleView
from database import SessionFactory, engine
from scripts.analytics_retention import preview
from setting import config


@skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PG and Redis")
class AnalyticsPrivacyPostgresTests(TestCase):
    def test_opt_in_published_only_no_identifiers_atomic_limits_and_retention_preview(self):
        self.assertEqual(engine.url.database, "vrn_history_integration")
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1"))
        self.assertTrue(config.redis.ping())
        clock = patch("services.analytics_privacy.time", return_value=1800000000)
        clock.start();self.addCleanup(clock.stop)
        prefix = "a18-ci:" + uuid4().hex
        app = create_app()
        app.config.update(TESTING=True, PUBLIC_BASE_URL="https://fixture.test",
                          CANONICAL_HOST_REDIRECT_ENABLED=False, CACHE_KEY_PREFIX=prefix,
                          ANALYTICS_FIRST_PARTY_ENABLED=False, ANALYTICS_YANDEX_ENABLED=False)
        with SessionFactory() as db:
            articles = [Article(title="Синтетическая аналитика", slug=uuid4().hex, content="<p>Учебная статья.</p>",
                                status=status) for status in ("published","draft")]
            db.add_all(articles)
            db.flush()
            ids = [row.id for row in articles]
            slugs = [row.slug for row in articles]
            historic = ArticleView(article_id=ids[0], viewed_at=datetime.utcnow()-timedelta(days=120),
                                  ip_address="203.0.113.9", session_id="historical-fixture",
                                  user_agent="legacy fixture", referrer="https://example.test/fixture",
                                  city="Legacy", duration_seconds=10, scroll_depth=20)
            db.add(historic)
            db.flush()
            historical_id = historic.id
            db.commit()
        self.addCleanup(self.cleanup, prefix, ids)
        client = app.test_client()
        origin = "https://fixture.test"
        path="/special/track-view"
        header = {"Origin":origin,"Sec-Fetch-Site":"same-origin","X-Analytics-Consent":"first-party-v1",
                  "X-Forwarded-For":"203.0.113.10","User-Agent":"fixture raw UA",
                  "Referer":"https://example.test/fixture"}
        payload = {"article_id":ids[0],"duration":42,"scroll_depth":85,"device_type":"mobile",
                   "event_nonce":uuid4().hex}

        self.assertEqual(204,client.post(path,json=payload,headers=header,base_url=origin).status_code)
        initial = client.get("/article/"+slugs[0],base_url=origin)
        self.assertEqual(200, initial.status_code)
        self.assertNotIn(b"analytics-privacy.js",initial.data)
        self.assertNotIn(b"metrika/tag.js",initial.data)
        app.config["ANALYTICS_FIRST_PARTY_ENABLED"]=True
        self.assertEqual(403,client.post(path,json=payload,base_url=origin).status_code)
        self.assertEqual(400,client.post(path,json={**payload,"session_id":"fixture"},headers=header,base_url=origin).status_code)
        self.assertEqual(404,client.post(path,json={**payload,"article_id":ids[1],"event_nonce":uuid4().hex},headers=header,base_url=origin).status_code)
        response=client.post(path,json=payload,headers=header,base_url=origin)
        self.assertEqual(204,response.status_code)
        self.assertIsNone(response.headers.get("Set-Cookie"))
        self.assertEqual(204,client.post(path,json=payload,headers=header,base_url=origin).status_code)
        with patch("services.analytics_privacy.ARTICLE_PER_MINUTE",1):
            self.assertEqual(204,client.post(path,json={**payload,"event_nonce":uuid4().hex},headers=header,base_url=origin).status_code)
        with patch("services.analytics_privacy.GLOBAL_PER_MINUTE",1):
            self.assertEqual(204,client.post(path,json={**payload,"event_nonce":uuid4().hex},headers=header,base_url=origin).status_code)
        with SessionFactory() as db:
            rows=list(db.scalars(select(ArticleView).where(ArticleView.article_id.in_(ids)).order_by(ArticleView.id)))
            self.assertEqual(2,len(rows))
            historical,current=rows
            self.assertEqual((historical_id,"203.0.113.9","historical-fixture"),(historical.id,historical.ip_address,historical.session_id))
            self.assertEqual((ids[0],42,85,"mobile"),(current.article_id,current.duration_seconds,current.scroll_depth,current.device_type))
            for field in ("ip_address","user_agent","referrer","session_id","country","city","browser","os"):
                self.assertIsNone(getattr(current,field),field)
            report=preview(db,90)
            self.assertGreaterEqual(report["rows_with_legacy_fields"],1)
            self.assertEqual(0,report["deleted"])
            self.assertIsNotNone(db.get(ArticleView,historical_id))
        keys=list(config.redis.scan_iter(prefix+":analytics-a18:*"))
        self.assertTrue(keys)
        self.assertTrue(all(config.redis.ttl(key)>0 for key in keys))
        self.assertTrue(all(b"203.0.113" not in key and b"fixture raw" not in key for key in keys))
        with SessionFactory() as db:
            db.get(Article,ids[0]).status="draft";db.commit()
        self.assertEqual(404,client.post(path,json={**payload,"event_nonce":uuid4().hex},headers=header,base_url=origin).status_code)

    @staticmethod
    def cleanup(prefix, ids):
        with SessionFactory() as db:
            db.query(ArticleView).filter(ArticleView.article_id.in_(ids)).delete(synchronize_session=False)
            db.query(Article).filter(Article.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
        keys=list(config.redis.scan_iter(prefix+":analytics-a18:*"))
        if keys:
            config.redis.delete(*keys)
