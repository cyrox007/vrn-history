"""Разрешения и сохранение оригиналов при исправлении архивного скана."""
from io import BytesIO
import unittest
from unittest.mock import patch, MagicMock

from sqlalchemy import select
from components.models import ArchiveClassification, ArchivePage, ArchivePageRevision, Article, ArticleCitation, UserActivity
from services.public_sources import public_research_source_ids, public_source_sitemap_ids
from services.archive_pages import replace_page_scan, change_page_visibility, page_links
from setting import config
import test_archive_pages as previous


class ArchivePublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        previous.ArchivePageRouteTests.setUpClass()

    def setUp(self):
        self.fixture = previous.ArchivePageRouteTests()
        self.fixture.setUp()
        self.db = self.fixture.db
        self.client = self.fixture.client
        self.source_id = self.fixture.source_id
        self.actor_id = self.fixture.fixture.admin_id
        self.target = self.fixture.url("admin.archive_source_pages", source_id=self.source_id)
        self.client.post(self.target, data={"action": "classify", "version": 0, "kind": "metric",
                                            "repository": "Служебное место"})
        self.fixture.upload()
        self.page_id = self.db.scalar(select(ArchivePage.id))
        self.old = self.fixture.data
        self.new = previous.sample_scan("JPEG", (40, 30))

    def tearDown(self):
        self.fixture.tearDown()

    def permission(self, action, version):
        return self.client.post(self.target, data={"action": action, "version": version})

    def visibility(self, action, revision):
        return self.client.post(self.target, data={"action": action, "page_id": self.page_id, "revision": revision})

    def replacement(self, revision=1, data=None):
        return self.client.post(self.target, data={"action": "replace", "page_id": self.page_id,
            "revision": revision, "reason": "Синтетическое исправление",
            "scan": (BytesIO(self.new if data is None else data), "new.jpg")})

    def test_document_grant_and_withdraw_preserve_scientific_evidence_threshold(self):
        self.db.delete(self.db.scalar(select(ArticleCitation)))
        self.db.commit()
        source_url = self.fixture.url("public.source_detail", source_id=self.source_id)
        scan_url = self.fixture.public_url(self.page_id, image=True)
        export_url = self.fixture.url("public.source_export", source_id=self.source_id, kind="bib")
        catalog_url = self.fixture.url("public.source_catalog") + "?digital=yes"
        sitemap_url = self.fixture.url("public.sitemap")
        self.visibility("publish", 1)
        self.assertEqual(404, self.client.get(scan_url).status_code)
        self.assertEqual(404, self.client.get(source_url).status_code)
        self.assertNotIn(self.source_id, public_source_sitemap_ids(self.db))
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            self.permission("document_publish", 1)
            self.assertTrue(send.called)
            send.reset_mock()
            self.permission("document_publish", 2)
            send.assert_not_called()
            self.assertEqual(200, self.client.get(source_url).status_code)
            self.assertNotIn("Служебное место".encode(), self.client.get(source_url).data)
            self.assertEqual(self.old, self.client.get(scan_url).data)
            self.assertIn(self.source_id, public_source_sitemap_ids(self.db))
            self.assertIn(source_url.encode(), self.client.get(sitemap_url).data)
            self.assertIn(source_url.encode(), self.client.get(catalog_url).data)
            self.assertEqual(200, self.client.get(export_url).status_code)
            self.assertEqual(set(), public_research_source_ids(self.db, {self.source_id}))
            self.permission("document_withdraw", 1)  # устаревшая форма
            self.assertEqual(200, self.client.get(scan_url).status_code)
            self.permission("document_withdraw", 2)
            self.assertTrue(send.called)
            self.assertEqual(404, self.client.get(source_url).status_code)
            self.assertEqual(404, self.client.get(scan_url).status_code)
            self.assertNotIn(self.source_id, public_source_sitemap_ids(self.db))
            self.assertNotIn(source_url.encode(), self.client.get(sitemap_url).data)
            self.assertNotIn(source_url.encode(), self.client.get(catalog_url).data)
            self.assertEqual(404, self.client.get(export_url).status_code)
        self.assertTrue(self.db.get(ArchivePage, self.page_id).is_public)
        self.assertEqual(["archive.source.classify", "archive.page.create", "archive.page.publish",
                          "archive.source.publish", "archive.source.withdraw"],
                         [r.action for r in self.db.query(UserActivity).order_by(UserActivity.id)])


    def test_withdraw_standalone_permission_does_not_remove_public_evidence(self):
        self.permission("document_publish", 1)
        self.visibility("publish", 1)
        self.permission("document_withdraw", 2)
        self.assertEqual(self.old, self.client.get(self.fixture.public_url(self.page_id, image=True)).data)
        self.assertEqual({self.source_id}, public_research_source_ids(self.db, {self.source_id}))

    def test_replacement_retains_identity_and_original_requires_new_permission(self):
        self.visibility("publish", 1)
        image_url = self.fixture.public_url(self.page_id, image=True)
        original_article = self.fixture.article
        snapshot = (original_article.content, original_article.updated_at, original_article.created_at)
        self.assertEqual(self.old, self.client.get(image_url).data)
        self.replacement()
        page = self.db.get(ArchivePage, self.page_id)
        self.assertEqual((self.page_id, "С. 12", 1, 2, False),
                         (page.id, page.locator, page.position, page.revision, page.is_public))
        self.assertEqual(self.new, page.scan_data)
        history = self.db.get(ArchivePageRevision, (self.page_id, 1))
        self.assertEqual(self.old, history.scan_data)
        self.assertTrue(history.was_public)
        self.assertEqual(404, self.client.get(image_url).status_code)
        self.assertEqual({}, page_links(self.db, [(self.source_id, "12")]))
        history_url = self.fixture.url("admin.archive_history", source_id=self.source_id, page_id=self.page_id)
        old_url = self.fixture.url("admin.archive_revision_image", source_id=self.source_id, page_id=self.page_id, revision=1)
        self.assertIn("Синтетическое исправление".encode(), self.client.get(history_url).data)
        self.assertEqual(self.old, self.client.get(old_url).data)
        self.assertIn("no-store", self.client.get(old_url).headers["Cache-Control"])
        self.visibility("publish", 1)
        self.assertEqual(404, self.client.get(image_url).status_code)
        self.replacement(2)  # идентичные байты, no-op
        self.assertEqual(1, self.db.query(ArchivePageRevision).count())
        self.visibility("publish", 2)
        self.assertEqual(self.new, self.client.get(image_url).data)
        self.assertEqual({(self.source_id, "12"): self.page_id}, page_links(self.db, [(self.source_id, "12")]))
        self.fixture.fixture._login_as(self.fixture.fixture.editor_id)
        self.assertNotEqual(200, self.client.get(old_url).status_code)
        self.assertNotEqual(200, self.client.get(history_url).status_code)
        original_article = self.db.get(Article, self.fixture.article_id, populate_existing=True)
        self.assertEqual(snapshot, (original_article.content, original_article.updated_at, original_article.created_at))
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action="archive.page.replace").count())

    def test_replacement_failure_rolls_back_and_stale_version_is_rejected(self):
        self.visibility("publish", 1)
        with patch("services.archive_pages.stage_activity", side_effect=ValueError("synthetic")):
            self.replacement()
        page = self.db.get(ArchivePage, self.page_id)
        self.assertEqual((self.old, 1, True), (page.scan_data, page.revision, page.is_public))
        self.assertEqual(0, self.db.query(ArchivePageRevision).count())
        self.assertEqual(["archive.source.classify", "archive.page.create", "archive.page.publish"],
                         [r.action for r in self.db.query(UserActivity).order_by(UserActivity.id)])
        self.replacement()
        with self.assertRaises(ValueError):
            replace_page_scan(self.db, self.actor_id, self.source_id, self.page_id,
                              expected_revision=1, reason="устаревшая", stream=BytesIO(self.old))
        self.db.rollback()
        self.assertEqual(self.new, self.db.get(ArchivePage, self.page_id).scan_data)
        self.assertEqual(["archive.source.classify", "archive.page.create", "archive.page.publish", "archive.page.replace"],
                         [r.action for r in self.db.query(UserActivity).order_by(UserActivity.id)])
