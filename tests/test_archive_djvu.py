"""Настоящее декодирование синтетической книги, права и сохранность оригинала."""
from io import BytesIO
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from djvu_fixture import synthetic_djvu
from sqlalchemy import select
from components.models import ArchiveDjVuDocument, ArchivePage, ArchivePageRevision
from services.archive_djvu import page_count, render_page
from services.archive_import import _file, prepare_manifest, run
from services.archive_pages import prepare_scan, replace_page_scan
from services.archive_ocr import request_ocr, process_one
from services.archive_ocr_fragments import scan_preview
import test_archive_pages as previous


class DjVuValidationTests(unittest.TestCase):
    def test_bad_signature_truncated_and_indirect_rejected(self):
        for data in (b"not DjVu", b"AT&TFORM\0\0\0\x04DJVUjunk",
                     b"AT&TFORM\0\0\0\x0fDJVMDIRM\0\0\0\x03\x01\0\x01"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                page_count(data)

    def test_missing_tool_is_explicit(self):
        dummy = b"AT&TFORM\0\0\0\x04DJVU"
        with patch("services.archive_djvu.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "DjVuLibre"):
                render_page(dummy, 1, 20000000, 6291456)

    def test_page_argument_not_applied_to_raster(self):
        with self.assertRaises(ValueError):
            prepare_scan(BytesIO(previous.sample_scan()), 1)


@unittest.skipUnless(all(shutil.which(x) for x in ("c44", "djvm", "ddjvu", "djvused", "prlimit")),
                     "requires DjVuLibre (djvulibre-bin) and prlimit")
class DjVuRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        previous.ArchivePageRouteTests.setUpClass()
        cls.data = synthetic_djvu()

    def setUp(self):
        self.fixture = previous.ArchivePageRouteTests()
        self.fixture.setUp()
        self.db = self.fixture.db
        self.client = self.fixture.client
        self.source = self.fixture.source_id
        self.admin = self.fixture.fixture.admin_id

    def tearDown(self):
        self.fixture.tearDown()

    def upload(self, position, selected):
        return self.client.post(self.fixture.url("admin.archive_source_pages", source_id=self.source),
                                data={"action":"upload", "locator":str(11+position), "position":position,
                                      "djvu_page":selected, "scan":(BytesIO(self.data),"book.djvu")})

    def test_pages_preview_acl_and_revision_original(self):
        for position, selected in ((1,1),(2,2)):
            self.assertEqual(302, self.upload(position, selected).status_code)
        pages = self.db.scalars(select(ArchivePage).order_by(ArchivePage.position)).all()
        self.assertEqual([1, 2], [p.djvu_page for p in pages])
        first, second = pages
        self.assertNotEqual(first.sha256, second.sha256)
        self.assertEqual(1, self.db.query(ArchiveDjVuDocument).count())
        self.assertEqual(self.data, self.db.get(ArchiveDjVuDocument, first.djvu_sha256).data)
        first_id, second_id = first.id, second.id
        first_raster = first.scan_data
        self.assertEqual(302, self.fixture.visibility(first_id, "publish").status_code)
        assert not self.db.get(ArchivePage,second_id).is_public
        first_url = self.fixture.public_url(first_id, image=True)
        other_url = self.fixture.public_url(second_id, image=True)
        self.assertEqual(first_raster, self.client.get(first_url + "?original=1").data)
        self.assertEqual("image/png", self.client.get(first_url).mimetype)
        self.assertEqual(404, self.client.get(other_url).status_code)
        original = self.fixture.url("admin.archive_image",source_id=self.source,page_id=first_id)+"?original=1"
        response = self.client.get(original)
        self.assertEqual(self.data,response.data)
        self.assertEqual("image/vnd.djvu",response.mimetype)
        self.assertIn("attachment",response.headers["Content-Disposition"])
        self.assertIn("no-store",response.headers["Cache-Control"])
        self.assertTrue(request_ocr(self.db,self.admin,self.source,first_id,1, profile="eng"))
        self.db.commit()
        self.assertTrue(process_one(self.fixture.fixture.Session))
        from components.models import ArchiveOCR
        self.db.expire_all()
        job = self.db.get(ArchiveOCR, (first_id,1))
        self.assertEqual("recognized", job.status)
        self.assertIn("PAGE", job.raw_text)
        self.assertTrue(scan_preview(self.db,self.source,first_id,1).getvalue().startswith(b"\xff\xd8"))
        self.assertTrue(replace_page_scan(self.db, self.admin, self.source, first_id, expected_revision=1,
                        reason="Другая страница", stream=BytesIO(self.data), djvu_page=2))
        self.db.commit()
        self.assertFalse(self.db.get(ArchivePage,first_id).is_public)
        self.assertEqual(1,self.db.get(ArchivePageRevision,(first_id,1)).djvu_page)
        history = self.fixture.url("admin.archive_revision_image",source_id=self.source,page_id=first_id,revision=1)+"?original=1"
        self.assertEqual(self.data,self.client.get(history).data)
        wrong = self.fixture.url("admin.archive_image",source_id=self.source+100,page_id=first_id)+"?original=1"
        self.assertEqual(404,self.client.get(wrong).status_code)
        self.fixture.fixture._login_as(self.fixture.fixture.editor_id)
        for url in (original,history):
            self.assertNotEqual(self.data, self.client.get(url).data)
        with self.client.session_transaction() as session: session.clear()
        for url in (original,history):
            self.assertNotEqual(self.data, self.client.get(url).data)

    def test_invalid_page_and_manifest_idempotence(self):
        self.upload(1,3)
        self.assertEqual(0, self.db.query(ArchivePage).count())
        self.assertEqual(0, self.db.query(ArchiveDjVuDocument).count())
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder/"book.djvu").write_bytes(self.data)
            file = folder/"manifest.json"
            file.write_text(json.dumps({"source_id":self.source,"pages":[
                {"locator":str(11+i),"position":i,"file":"book.djvu","sha256":sha256(self.data).hexdigest(),"djvu_page":i}
                for i in (1,2)]}))
            with patch("services.archive_import._file", wraps=_file) as reader:
                self.assertEqual(2,run(self.db,actor_id=self.admin,manifest_path=file)["new"])
            self.assertEqual(["manifest.json", "book.djvu"], [call.args[1] for call in reader.call_args_list])
            _, entries = prepare_manifest(file)
            self.assertEqual([1, 2], [entry[2]["djvu_page"] for entry in entries])
            self.assertIs(entries[0][2]["_djvu"][0], entries[1][2]["_djvu"][0])
            self.assertNotEqual(entries[0][2]["sha256"], entries[1][2]["sha256"])
            self.assertEqual(0,self.db.query(ArchiveDjVuDocument).count())
            self.db.rollback()
            self.assertEqual(2,run(self.db,actor_id=self.admin,manifest_path=file,apply=True)["created"])
            self.db.commit()
            self.assertEqual(1,self.db.query(ArchiveDjVuDocument).count())
            self.assertEqual(2,run(self.db,actor_id=self.admin,manifest_path=file,apply=True)["unchanged"])
        with self.assertRaises(ValueError):
            render_page(self.data,1,100,6291456)
