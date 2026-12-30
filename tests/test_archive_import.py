"""Классификация и пакетный импорт: только синтетические документы."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import event, select
from components.models import ArchiveClassification, ArchivePage, ResearchSource, UserActivity
from services.archive_import import _file, prepare_manifest, run
from services.archive_classification import save_classification
from services.archive_pages import change_page_visibility, page_links
import test_archive_pages as previous


class ArchiveImportTests(unittest.TestCase):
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
        self.directory = TemporaryDirectory()
        self.path = Path(self.directory.name) / "manifest.json"
        self.data = previous.sample_scan()
        (self.path.parent / "page.png").write_bytes(self.data)
        self.rows = [dict(locator=str(i + 12), position=i+1, file="page.png",
                          sha256=sha256(self.data).hexdigest()) for i in range(3)]
        self.write()

    def tearDown(self):
        self.directory.cleanup()
        self.fixture.tearDown()

    def write(self, rows=None, **extra):
        self.path.write_text(json.dumps({"source_id": self.source_id,
                                         "pages": self.rows if rows is None else rows, **extra}))

    def import_run(self, **kw):
        return run(self.db, actor_id=self.actor_id, manifest_path=self.path, **kw)

    def test_preview_no_dml_apply_and_repeat_preserve_exact_links(self):
        writes = []
        def observe(conn, cursor, statement, params, context, many):
            if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
                writes.append(statement)
        bind = self.db.get_bind()
        event.listen(bind, "before_cursor_execute", observe)
        try:
            plan = self.import_run()
            self.assertEqual(3, plan["new"])
            self.assertEqual(0, plan["created"])
            self.assertEqual([], writes)
        finally:
            event.remove(bind, "before_cursor_execute", observe)
        applied = self.import_run(apply=True)
        self.db.commit()
        self.assertEqual(3, applied["created"])
        pages = self.db.scalars(select(ArchivePage).order_by(ArchivePage.position)).all()
        self.assertTrue(all(not page.is_public and page.scan_data == self.data for page in pages))
        self.assertEqual({}, page_links(self.db, [(self.source_id, "12")]))
        change_page_visibility(self.db, self.actor_id, self.source_id, pages[0].id, public=True, expected_revision=1)
        self.db.commit()
        self.assertEqual({(self.source_id, "12"): pages[0].id},
                         page_links(self.db, [(self.source_id, "12"), (self.source_id, "12–13")]))
        repeated = self.import_run(apply=True)
        self.db.commit()
        self.assertEqual((0, 3), (repeated["created"], repeated["unchanged"]))
        self.assertEqual(3, self.db.query(UserActivity).filter_by(action="archive.page.create").count())
        self.assertTrue(pages[0].is_public)

    def test_conflict_prevents_partial_apply_and_stale_plan_is_rechecked(self):
        self.assertTrue(self.import_run()["ready"])
        self.fixture.upload(locator="13", position=2, data=previous.sample_scan("JPEG"))
        result = self.import_run(apply=True)
        self.assertFalse(result["ready"])
        self.assertEqual([2], result["conflict_positions"])
        self.assertEqual(0, result["created"])
        self.db.commit()
        self.assertEqual(1, self.db.query(ArchivePage).count())

    def test_invalid_manifest_aborts_before_any_write(self):
        invalid = [
            [{**self.rows[0], "sha256": "0"*64}],
            [{**self.rows[0], "file": "../page.png"}],
            [{**self.rows[0], "file": ["page.png"]}],
            [self.rows[0], {**self.rows[1], "locator": "С. 12"}],
            [self.rows[0], {**self.rows[1], "position": 1}],
            [{**self.rows[0], "is_public": True}],
            [{**self.rows[0], "position": True}],
        ]
        for rows in invalid:
            with self.subTest(rows=rows), self.assertRaises((ValueError, OSError)):
                self.write(rows)
                self.import_run(apply=True)
        self.write()
        (self.path.parent / "link.png").symlink_to(self.path.parent / "page.png")
        self.write([{**self.rows[0], "file": "link.png"}])
        with self.assertRaises(OSError):
            self.import_run(apply=True)
        self.assertEqual(0, self.db.query(ArchivePage).count())

    def test_repeated_filename_is_read_once_and_each_digest_checked(self):
        with patch("services.archive_import._file", wraps=_file) as reader:
            source_id, entries = prepare_manifest(self.path)
        self.assertEqual(self.source_id, source_id)
        self.assertEqual(3, len(entries))
        self.assertEqual(["manifest.json", "page.png"], [call.args[1] for call in reader.call_args_list])
        self.assertTrue(all(entry[2]["scan_data"] == self.data for entry in entries))

        self.write([self.rows[0], {**self.rows[1], "sha256": "0"*64}])
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            self.import_run(apply=True)
        self.assertEqual(0, self.db.query(ArchivePage).count())

    def test_input_aliases_and_independent_raster_budget_are_bounded(self):
        self.write(self.rows[:2])
        with patch("services.archive_import.MAX_TOTAL_BYTES", len(self.data)):
            with self.assertRaisesRegex(ValueError, "Суммарный размер растров"):
                self.import_run(apply=True)

        # Even two distinct names with the same digest consume input bytes twice.
        (self.path.parent / "alias.png").write_bytes(self.data)
        self.write([self.rows[0], {**self.rows[1], "file": "alias.png"}])
        with patch("services.archive_import.MAX_TOTAL_BYTES", len(self.data)):
            with self.assertRaisesRegex(ValueError, "Недопустимый размер файла"):
                self.import_run(apply=True)

        self.write(self.rows[:1])
        with patch("services.archive_import.MAX_SCAN_BYTES", len(self.data) - 1):
            with self.assertRaisesRegex(ValueError, "Недопустимый размер файла"):
                self.import_run(apply=True)
        self.assertEqual(0, self.db.query(ArchivePage).count())

    def test_permission_and_rollback(self):
        self.write()
        with self.assertRaises(PermissionError):
            run(self.db, actor_id=999999, manifest_path=self.path, apply=True)
        with self.assertRaises(PermissionError):
            run(self.db, actor_id=self.fixture.fixture.editor_id, manifest_path=self.path)
        with patch("services.archive_pages._audit", side_effect=ValueError("synthetic rollback")):
            with self.assertRaises(ValueError):
                self.import_run(apply=True)
        self.db.rollback()
        self.assertEqual(0, self.db.query(ArchivePage).count())
        self.assertEqual(0, self.db.query(UserActivity).filter_by(action="archive.page.create").count())

    def test_classification_form_filter_stale_and_noop_preserve_source(self):
        source = self.db.get(ResearchSource, self.source_id)
        original = (source.title, source.archive_code, source.fingerprint, source.updated_at)
        target = self.fixture.url("admin.archive_source_pages", source_id=self.source_id)
        values = dict(action="classify", version="0", kind="metric", repository=" Архив  1 ",
                      fund="01", inventory="2", file_number="3")
        self.assertEqual(302, self.client.post(target, data=values).status_code)
        row = self.db.get(ArchiveClassification, self.source_id)
        self.assertEqual(("Архив 1", "01", 1), (row.repository, row.fund, row.version))
        self.assertIn(b'name="version" value="1"', self.client.get(target).data)
        catalog = self.fixture.url("admin.archive_sources")
        self.assertIn(source.title.encode(), self.client.get(catalog + "?kind=metric&fund=01").data)
        self.assertNotIn(source.title.encode(), self.client.get(catalog + "?kind=map").data)
        self.assertEqual(302, self.client.post(target, data={**values, "kind": "map"}).status_code)
        self.assertEqual("metric", self.db.get(ArchiveClassification, self.source_id).kind)
        self.assertFalse(save_classification(self.db, self.actor_id, self.source_id, values, expected_version=1))
        self.db.commit()
        self.assertEqual(["archive.source.classify"], [r.action for r in self.db.query(UserActivity).all()])
        self.assertEqual(original, (source.title, source.archive_code, source.fingerprint, source.updated_at))
        public = self.client.get(self.fixture.url("public.source_detail", source_id=self.source_id))
        self.assertNotIn("Архив 1".encode(), public.data)
