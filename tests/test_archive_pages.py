"""Проверки первого этапа электронного архива на синтетических сканах."""
from hashlib import sha256
from io import BytesIO
import unittest
from unittest.mock import patch, MagicMock
from uuid import uuid4

from PIL import Image
from sqlalchemy import event, select

from components.models import (ArchivePage, Article, ArticleCitation, ArticleProfile,
                               EventCitation, HistoricalEntity, HistoricalEvent,
                               HistoricalEventParticipant, ResearchSource, UserActivity)
from services.archive_pages import add_page, change_page_visibility, page_links, scan_info
from setting import config
import test_admin_runtime_routes as admin_routes


def sample_scan(fmt="PNG", size=(20, 12)):
    data = BytesIO()
    Image.new("RGB", size, (103, 140, 80)).save(data, format=fmt)
    return data.getvalue()


class ScanValidationTests(unittest.TestCase):
    def test_supported_formats_preserve_exact_bytes_and_checksum(self):
        for fmt, media in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")):
            with self.subTest(fmt=fmt):
                data = sample_scan(fmt)
                result = scan_info(BytesIO(data))
                self.assertEqual(data, result["scan_data"])
                self.assertEqual(sha256(data).hexdigest(), result["sha256"])
                self.assertEqual(media, result["media_type"])
                self.assertEqual((20, 12), (result["width"], result["height"]))

    def test_reject_invalid_oversized_and_multiframe(self):
        for data in (b"", b"invalid scan"):
            with self.assertRaises(ValueError):
                scan_info(BytesIO(data))
        with patch("services.archive_pages.MAX_SCAN_BYTES", 10):
            with self.assertRaises(ValueError):
                scan_info(BytesIO(sample_scan()))
        with patch("services.archive_pages.MAX_SCAN_PIXELS", 100):
            with self.assertRaises(ValueError):
                scan_info(BytesIO(sample_scan()))
        frames = BytesIO()
        Image.new("RGB", (10, 10), "red").save(frames, "PNG", save_all=True,
            append_images=[Image.new("RGB", (10, 10), "blue")], duration=100)
        with self.assertRaises(ValueError):
            scan_info(BytesIO(frames.getvalue()))


class ArchivePageRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin_routes.AdminRuntimeRouteTests.setUpClass()

    def setUp(self):
        self.fixture = admin_routes.AdminRuntimeRouteTests()
        self.fixture.setUp()
        self.db = self.fixture.db
        self.client = self.fixture.client
        self.source = ResearchSource(title="Синтетическая ведомость", source_type="archive",
                                     archive_code="Ф. 1 Оп. 2", fingerprint=uuid4().hex)
        self.article = self.fixture._fresh(Article, self.fixture.article_id)
        # "churches" зарезервирован для канонических исторических карточек.
        self.article.category.slug = "archive-fixture-category"
        self.citation = ArticleCitation(article=self.article, source=self.source, pages="12")
        self.db.add(self.citation)
        self.db.flush()
        self.article.content = f'<p>Синтетический текст <sup data-citation-key="{self.citation.citation_key}">[1]</sup></p>'
        self.db.commit()
        self.source_id = self.source.id
        self.article_id = self.article.id
        self.data = sample_scan()

    def tearDown(self):
        self.fixture.tearDown()

    def url(self, endpoint, **params):
        return self.fixture._url(endpoint, **params)

    def upload(self, locator="12", position=1, data=None):
        return self.client.post(self.url("admin.archive_source_pages", source_id=self.source_id),
                                data={"action": "upload", "locator": locator, "position": str(position),
                                      "scan": (BytesIO(self.data if data is None else data), "fixture.png")})

    def visibility(self, page_id, action):
        return self.client.post(self.url("admin.archive_source_pages", source_id=self.source_id),
                                data={"action": action, "page_id": page_id, "revision": 1})

    def public_url(self, page_id, image=False, source_id=None):
        return self.url("public.archive_page_image" if image else "public.archive_page_detail",
                        source_id=source_id or self.source_id, page_id=page_id)

    def test_upload_publish_and_revoke_with_exact_link_and_source_gate(self):
        original = (self.article.content, self.article.created_at, self.article.updated_at)
        self.assertEqual(302, self.upload().status_code)
        page = self.db.scalar(select(ArchivePage))
        page_id = page.id
        self.assertEqual("С. 12", page.locator)
        self.assertFalse(page.is_public)
        self.assertEqual(self.data, page.scan_data)
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action="archive.page.create").count())
        admin_image = self.url("admin.archive_image", source_id=self.source_id, page_id=page_id)
        self.assertEqual(self.data, self.client.get(admin_image).data)
        page_url = self.public_url(page_id)
        image_url = self.public_url(page_id, image=True)
        for url in (page_url, image_url):
            self.assertEqual(404, self.client.get(url).status_code)
        catalog = self.url("public.source_catalog") + "?digital=yes"
        self.assertNotIn(self.source.title.encode(), self.client.get(catalog).data)
        self.assertEqual(302, self.visibility(page_id, "publish").status_code)
        self.assertEqual(302, self.visibility(page_id, "publish").status_code)  # no-op
        self.assertIn(self.source.title.encode(), self.client.get(catalog).data)
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action="archive.page.publish").count())
        self.client.get(self.url("public.source_detail", source_id=self.source_id))
        result = self.client.get(page_url)
        self.assertEqual(200, result.status_code, result.data[:500])
        self.assertIn(image_url.encode(), result.data)
        self.assertIn("noindex", result.headers["X-Robots-Tag"])
        from bs4 import BeautifulSoup
        from xml.etree import ElementTree
        doc = BeautifulSoup(result.data, "html.parser")
        self.assertEqual("noindex, follow", doc.select_one('meta[name=robots]')["content"])
        origin = self.fixture.app.config["PUBLIC_BASE_URL"]
        listing_path = self.url("public.archive_page_list", source_id=self.source_id)
        listed = self.client.get(listing_path)
        self.assertEqual("noindex, follow", listed.headers["X-Robots-Tag"])
        self.assertEqual("noindex, follow", BeautifulSoup(listed.data, "html.parser").select_one('meta[name=robots]')["content"])
        urls = {node.text for node in ElementTree.fromstring(self.client.get(self.url("public.sitemap")).data).findall(".//{*}loc")}
        self.assertIn(origin + self.url("public.source_detail", source_id=self.source_id), urls)
        self.assertNotIn(origin + listing_path, urls)
        self.assertNotIn(origin + page_url, urls)
        self.assertNotIn(origin + image_url, urls)

        scan = self.client.get(image_url)
        self.assertEqual(200, scan.status_code)
        self.assertEqual(self.data, scan.data)
        self.assertEqual("image/png", scan.mimetype)
        self.assertIn("no-store", scan.headers["Cache-Control"])
        self.assertEqual("nosniff", scan.headers["X-Content-Type-Options"])
        article_url = self.url("public.article_detail_with_category", category_slug="archive-fixture-category", article_slug="old-article")
        article = self.client.get(article_url)
        self.assertEqual(200, article.status_code)
        self.assertIn(page_url.encode(), article.data)
        listing = self.client.get(self.url("public.archive_page_list", source_id=self.source_id))
        self.assertIn(page_url.encode(), listing.data)
        self.assertEqual(404, self.client.get(self.public_url(page_id, image=True, source_id=self.source_id + 100)).status_code)
        self.assertEqual(302, self.visibility(page_id, "withdraw").status_code)
        self.assertEqual(404, self.client.get(image_url).status_code)
        self.assertNotIn(page_url.encode(), self.client.get(article_url).data)
        self.assertNotIn(self.source.title.encode(), self.client.get(catalog).data)
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action="archive.page.withdraw").count())
        self.assertEqual(302, self.visibility(page_id, "publish").status_code)
        citation = self.db.scalar(select(ArticleCitation).where(ArticleCitation.article_id == self.article_id))
        self.db.delete(citation)
        self.db.commit()
        self.assertEqual(404, self.client.get(page_url).status_code)
        self.assertEqual(404, self.client.get(image_url).status_code)
        article = self.fixture._fresh(Article, self.article_id)
        self.assertEqual(original, (article.content, article.created_at, article.updated_at))

    def test_upload_duplicate_and_invalid_scan_roll_back_no_audit(self):
        self.assertEqual(302, self.upload().status_code)
        self.assertEqual(302, self.upload(locator=" С. 12 ", position=2).status_code)
        self.assertEqual(302, self.upload(locator="13", position=1).status_code)
        self.assertEqual(302, self.upload(locator="13", position=2, data=b"not an image").status_code)
        self.assertEqual(1, self.db.query(ArchivePage).count())
        self.assertEqual(["archive.page.create"], [r.action for r in self.db.query(UserActivity).all()])
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action="archive.page.create").count())
        with patch("services.archive_pages.stage_activity", side_effect=ValueError("test rollback")):
            self.assertEqual(302, self.upload(locator="13", position=2).status_code)
        self.assertEqual(1, self.db.query(ArchivePage).count())
        self.assertEqual(["archive.page.create"], [r.action for r in self.db.query(UserActivity).all()])

    def test_source_prepare_audit_only_after_successful_commit(self):
        url = self.url("admin.archive_sources")
        fields = {"title": "Синтетическая подготовка", "archive_code": "Ф. 42",
                  "publication_year": "1900"}
        for invalid in ({**fields, "title": ""}, {**fields, "publication_year": "bad"}):
            self.assertEqual(302, self.client.post(url, data=invalid).status_code)
            self.assertEqual(0, self.db.query(UserActivity).count())
        self.assertEqual(302, self.client.post(url, data=fields).status_code)
        self.assertEqual(["archive.source.prepare"], [r.action for r in self.db.query(UserActivity).all()])
        with patch("views.dashboard.settings.archive.stage_activity", side_effect=ValueError("test rollback")) as stage:
            self.assertEqual(302, self.client.post(url, data=fields).status_code)
            stage.assert_called_once()
        self.assertEqual(["archive.source.prepare"], [r.action for r in self.db.query(UserActivity).all()])
        self.assertEqual(1, self.db.query(ResearchSource).filter_by(title=fields["title"]).count())

    def test_editor_and_guest_cannot_manage_or_preview_closed_scan(self):
        self.assertEqual(302, self.upload().status_code)
        page_id = self.db.scalar(select(ArchivePage.id))
        admin_image = self.url("admin.archive_image", source_id=self.source_id, page_id=page_id)
        self.fixture._login_as(self.fixture.editor_id)
        self.assertEqual(302, self.client.get(admin_image).status_code)
        self.assertEqual(302, self.upload(locator="13", position=2).status_code)
        self.assertEqual(302, self.visibility(page_id, "publish").status_code)
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(302, self.client.get(admin_image).status_code)
        self.assertEqual(404, self.client.get(self.public_url(page_id, image=True)).status_code)
        self.assertEqual(1, self.db.query(ArchivePage).count())
        self.assertFalse(self.db.get(ArchivePage, page_id).is_public)

    def test_existing_source_identity_reused_and_unlinked_source_hidden(self):
        url = self.url("admin.archive_sources")
        fields = {"title": "Новая метрическая книга", "archive_code": "Ф. 42", "publication_year": "1900"}
        for _ in range(2):
            self.assertEqual(302, self.client.post(url, data=fields).status_code)
        rows = self.db.scalars(select(ResearchSource).where(ResearchSource.title == fields["title"])).all()
        self.assertEqual(1, len(rows))
        source = rows[0]
        page = add_page(self.db, self.fixture.admin_id, source.id, locator="Л. 3", position=1,
                        stream=BytesIO(self.data))
        change_page_visibility(self.db, self.fixture.admin_id, source.id, page.id, public=True, expected_revision=1)
        self.db.commit()
        self.assertEqual(404, self.client.get(self.public_url(page.id, source_id=source.id)).status_code)

    def test_indexnow_only_public_source_and_catalogue_changes(self):
        self.assertEqual(302, self.upload().status_code)
        page_id = self.db.scalar(select(ArchivePage.id))
        base = self.fixture.app.config["PUBLIC_BASE_URL"]
        expected = {base + self.url("public.source_detail", source_id=self.source_id),
                    base + self.url("public.source_catalog")}
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            self.assertEqual(302, self.visibility(page_id, "publish").status_code)
            self.assertEqual(expected, set(send.call_args.kwargs["json"]["urlList"]))
            send.reset_mock()
            self.assertEqual(302, self.visibility(page_id, "publish").status_code)
            send.assert_not_called()
            self.assertEqual(302, self.visibility(page_id, "withdraw").status_code)
            self.assertEqual(expected, set(send.call_args.kwargs["json"]["urlList"]))
            send.reset_mock()
            self.db.delete(self.db.scalar(select(ArticleCitation)))
            self.db.commit()
            self.assertEqual(302, self.visibility(page_id, "publish").status_code)
            send.assert_not_called()

    def test_paged_metadata_does_not_read_binary_column(self):
        data = scan_info(BytesIO(self.data))
        for i in range(1, 33):
            self.db.add(ArchivePage(source_id=self.source_id, locator=f"С. {i}", position=i,
                                    is_public=i != 32, **data))
        self.db.commit()
        statements = []
        def trace(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(self.fixture.engine, "before_cursor_execute", trace)
        try:
            path = self.url("public.archive_page_list", source_id=self.source_id)
            response = self.client.get(path + "?page=2")
            self.assertEqual(200, response.status_code)
            self.assertIn("С. 31".encode(), response.data)
            self.assertNotIn("С. 32".encode(), response.data)
            self.assertNotIn("С. 30".encode(), response.data)
            self.assertEqual(404, self.client.get(path + "?page=3").status_code)
        finally:
            event.remove(self.fixture.engine, "before_cursor_execute", trace)
        self.assertFalse(any("scan_data" in statement.lower() for statement in statements))

    def test_event_page_links_match_only_exact_locator_without_loading_scans(self):
        entity = HistoricalEntity(kind="person", canonical_name="Персона", slug="archive-person",
                                  primary_article_id=self.article_id)
        self.db.add(entity)
        self.db.flush()
        self.db.add(ArticleProfile(article_id=self.article_id, entity_id=entity.id, kind="person"))
        historical_event = HistoricalEvent(event_type="service", title="Событие", origin_article_id=self.article_id,
                                           date_qualifier="exact", start_year=1901)
        historical_event.participants.append(HistoricalEventParticipant(entity_id=entity.id))
        historical_event.citations.append(EventCitation(source_id=self.source_id, pages="12"))
        self.db.add(historical_event)
        self.db.flush()
        page = add_page(self.db, self.fixture.admin_id, self.source_id, locator="12", position=1,
                        stream=BytesIO(self.data))
        change_page_visibility(self.db, self.fixture.admin_id, self.source_id, page.id, public=True, expected_revision=1)
        self.db.commit()
        page_url = self.public_url(page.id)
        response = self.client.get(self.url("public.person_detail", entity_slug=entity.slug))
        self.assertEqual(200, response.status_code, response.data[:300])
        self.assertIn(page_url.encode(), response.data)
        statements = []
        def trace(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(self.fixture.engine, "before_cursor_execute", trace)
        try:
            result = page_links(self.db, [(self.source_id, value) for value in ("12", "С. 12", "12–13", "Л. 12", "12 об.")])
        finally:
            event.remove(self.fixture.engine, "before_cursor_execute", trace)
        self.assertEqual({(self.source_id, "12"): page.id, (self.source_id, "С. 12"): page.id}, result)
        self.assertEqual(1, len(statements))
        self.assertNotIn("scan_data", statements[0])
