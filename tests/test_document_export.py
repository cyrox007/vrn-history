"""Independent package and text checks for the public-document renderers."""
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
import shutil
import subprocess
import tempfile
import unittest

from docx import Document
from PIL import Image

from services.document_export import render_docx, render_pdf
from setting import config


def fixture():
    notes = tuple(SimpleNamespace(
        citation_key=str(number), number=number, reference="ГАВО. Ф. 1. Д. 2.",
        quote="Ѣздокъ и α", note="лист", url="https://example.test/scan",
    ) for number in range(1, 101))
    return SimpleNamespace(
        title="Церковная исторія", author="Иван Петров, иер.",
        published_on=date(2025, 1, 1), generated_on=date(2026, 12, 21),
        canonical_url="https://example.test/articles/1", article_reference="Иван Петров. Церковная исторія.",
        html=("<h2>Глава</h2><p><strong>Ѣздокъ и α: заключение.</strong>" +
              "".join(f'<sup data-citation-key="{n.citation_key}">?</sup>' for n in notes) +
              '</p><p><sup data-citation-key="1">?</sup> Повтор</p>'
              '<blockquote><p><em>Цитата.</em></p></blockquote>'
              '<ol><li>Первый<ul><li>Вложенный</li></ul></li></ol>'
              '<table><tr><th colspan="2">Архив</th></tr><tr><td>Фонд</td><td>Дело</td></tr></table>'
              '<figure><img src="/media/previews/figure.png"><figcaption>Подпись сохранена</figcaption></figure>'
              '<figure><img src="https://example.test/illustration.png"><figcaption>Внешняя подпись</figcaption></figure>'
              '<p><a href="https://example.test/text"><u>Ссылка</u></a> H<sub>2</sub>O</p>'),
        notes=notes, bibliography=(SimpleNamespace(
            reference="Ведомости", url="https://example.test/scan", locators=(("С. 1", "Прим."),),
        ),), cover_url="/static/uploads/previews/figure.png",
    )


class DocumentExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        Image.new("RGB", (20, 40), (200, 201, 202)).save(Path(self.temp.name) / "figure.png")
        upload = patch.object(config, "UPLOAD_FOLDER", self.temp.name)
        upload.start()
        self.addCleanup(upload.stop)

    def test_docx_package_is_editable_with_repeated_citation_and_native_table(self):
        raw = render_docx(fixture())
        document = Document(BytesIO(raw))
        self.assertEqual("Архив", document.tables[0].cell(0, 0).text)
        self.assertEqual("Дело", document.tables[0].cell(1, 1).text)
        self.assertIn("Церковная исторія", "\n".join(p.text for p in document.paragraphs))
        document.paragraphs[0].text = "Редактируемое название"
        edited = BytesIO()
        document.save(edited)
        self.assertEqual("Редактируемое название", Document(BytesIO(edited.getvalue())).paragraphs[0].text)
        with ZipFile(BytesIO(raw)) as archive:
            xml = archive.read("word/document.xml").decode()
            relationships = archive.read("word/_rels/document.xml.rels").decode()
        self.assertEqual(2, xml.count('w:anchor="note_1"'))
        self.assertEqual(1, xml.count('w:name="note_100"'))
        self.assertIn('w:anchor="ref_100"', xml)
        self.assertIn("w:numId", xml)
        self.assertIn("Подпись сохранена", xml)
        self.assertIn("Внешняя подпись", xml)
        self.assertIn("Изображение недоступно", xml)
        self.assertIn("https://example.test/text", relationships)
        self.assertNotIn("illustration.png", relationships)
        self.assertEqual(2, len(document.inline_shapes))

    @unittest.skipUnless(Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file(), "fonts-dejavu-core")
    def test_pdf_a4_and_searchable_historical_text(self):
        raw = render_pdf(fixture())
        self.assertTrue(raw.startswith(b"%PDF-"))
        self.assertIn(b"/Type /Page", raw)
        self.assertIn(b"/Subtype /Link", raw)
        self.assertIn(b"/Subtype /Image", raw)
        if shutil.which("pdftotext"):
            extracted = subprocess.check_output(["pdftotext", "-", "-"], input=raw, timeout=10).decode()
            for item in ("Церковная исторія", "Ѣздокъ и α: заключение.", "Подпись сохранена",
                         "Внешняя подпись", "Изображение недоступно", "[100]"):
                self.assertIn(item, extracted)
        if shutil.which("pdfinfo"):
            info = subprocess.check_output(["pdfinfo", "-"], input=raw, timeout=10).decode()
            self.assertRegex(info, r"Page size:.*A4")

    def test_refuses_oversized_input_and_handles_missing_metadata(self):
        article = fixture()
        article.html = "я" * 400_000
        for render in (render_docx,):
            with self.assertRaisesRegex(ValueError, "слишком велик"):
                render(article)
        article.html = "<p>Документ без автора и источников.</p>"
        article.author = ""
        article.published_on = None
        article.notes, article.bibliography, article.cover_url = (), (), None
        document = Document(BytesIO(render_docx(article)))
        self.assertNotIn("Научные примечания", "\n".join(p.text for p in document.paragraphs))
