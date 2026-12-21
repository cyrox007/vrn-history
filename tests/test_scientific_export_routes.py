"""Public HTTP attachments, freshness and bounded rendering."""
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from io import BytesIO

from sqlalchemy import select

from components.models import ArticleCitation
from services.research_data import sync_article_research
import test_public_routes_runtime as public_tests
from test_article_footnotes import citation, marker
from test_research_sources import payload
from views.public.scientific_export import MIME


class ScientificExportRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_tests.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_tests.PublicRouteRuntimeTests()
        self.fixture.setUp()

    def tearDown(self):
        self.fixture.tearDown()

    def seed(self, article, issue="13"):
        note = citation(pages="314", archive_code="ГАВО Ф. 1", issue=issue)
        article.content = "<p>Кириллица ѣ и цитата " + marker(note) + "</p>"
        sync_article_research(self.fixture.db, article, payload(note))
        self.fixture.db.commit()
        return self.fixture.db.scalar(select(ArticleCitation.source_id).where(
            ArticleCitation.article_id == article.id))

    def download(self, path, ext, specimen):
        response = self.fixture._get(path)
        self.assertEqual(response.status_code, 200, response.data[:350])
        self.assertEqual(response.mimetype, MIME[ext].split(";")[0])
        self.assertTrue(response.data.startswith(specimen))
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        self.assertIn("filename*=UTF-8", response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])
        return response

    def test_exact_formats_and_native_docx_text(self):
        article = self.fixture.article
        source_id = self.seed(article)
        path = f"/article/{article.slug}/export/"
        docx = self.download(path + "docx", "docx", b"PK")
        with ZipFile(BytesIO(docx.data)) as archive:
            document = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("Кириллица ѣ", document)
            self.assertIn("Иерей Иван Петров", document)
            self.assertNotIn("Скачать / Экспорт", document)
        self.download(path + "pdf", "pdf", b"%PDF-")
        for kind in ("cite", "sources"):
            self.download(path + kind + ".bib", "bib", b"@")
            self.download(path + kind + ".ris", "ris", b"TY  -")
        self.download(f"/sources/{source_id}/export/bib", "bib", b"@")
        self.download(f"/sources/{source_id}/export/ris", "ris", b"TY  -")
        self.assertEqual(1, len(article.citations))
        self.assertIn("data-citation-key", article.content)

    def test_closed_resources_and_altered_article_are_rechecked(self):
        draft = self.fixture.draft
        closed = self.seed(draft, issue="99")
        article = self.fixture.article
        visible = self.seed(article)
        path = f"/article/{article.slug}/export/"
        self.assertEqual(404, self.fixture._get(f"/article/{draft.slug}/export/docx").status_code)
        self.assertEqual(404, self.fixture._get(f"/sources/{closed}/export/ris").status_code)
        before = self.download(path + "cite.bib", "bib", b"@").data
        article = self.fixture.db.merge(article)
        article.title = "Изменённый заголовок"
        self.fixture.db.commit()
        after = self.download(path + "cite.bib", "bib", b"@").data
        self.assertNotEqual(before, after)
        self.assertIn("Изменённый заголовок".encode(), after)
        article = self.fixture.db.merge(article)
        article.status = "draft"
        self.fixture.db.commit()
        self.assertEqual(404, self.fixture._get(path + "cite.bib").status_code)
        self.assertEqual(404, self.fixture._get(f"/sources/{visible}/export/bib").status_code)
        self.assertEqual(404, self.fixture._get(path + "unsupported").status_code)

    def test_bounds_and_busy_message_do_not_publish_partial_file(self):
        path = f"/article/{self.fixture.article.slug}/export/pdf"
        with patch("views.public.scientific_export.MAX_BYTES", 1), patch(
            "views.public.scientific_export.render_pdf", return_value=b"%PDF-"
        ):
            response = self.fixture._get(path)
        self.assertEqual(422, response.status_code)
        self.assertNotIn("Content-Disposition", response.headers)
        with patch("views.public.scientific_export.DOCUMENT_SLOTS") as slot:
            slot.acquire.return_value = False
            response = self.fixture._get(path)
            slot.release.assert_not_called()
        self.assertEqual(503, response.status_code)
        self.assertIn("Retry-After", response.headers)
        self.assertIn("no-store", response.headers["Cache-Control"])
