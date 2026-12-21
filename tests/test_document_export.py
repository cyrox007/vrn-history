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
from utils.html_sanitizer import sanitize_rich_html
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

def complex_fixture():
    article = fixture()
    article.notes = article.notes[:1]
    article.cover_url = None
    article.html = (
        '<p><a id="note_1" href="#old">Текстъ къ примѣчанію</a> ДОИЗОБРАЖЕНИЯ '
        '<img src="/media/previews/figure.png" alt="Между словами"> ПОСЛЕИЗОБРАЖЕНИЯ '
        '<sup data-citation-key="1">?</sup></p>'
        '<blockquote><p>До цитаты<br><img src="/media/previews/figure.png" alt="Цитата">'
        'Конец цитаты</p></blockquote>'
        '<ol><li><p>Нумерованный абзац</p><img src="/media/previews/figure.png" alt="Номер">'
        '<ul><li><img src="/media/previews/figure.png" alt="Вложенный список">Вложенный пункт</li></ul>'
        'Продолжение списка</li></ol>'
        '<table><tr><th>Название</th><th>Сведения</th></tr>'
        '<tr><td colspan="2"><p><a name="old"></a>Самостоятельный абзац A</p>'
        '<p>Самостоятельный абзац B <a href="#note_1">К старому тексту</a></p>'
        '<figure><img src="/media/previews/figure.png" alt="Объединённая ячейка">'
        '<figcaption>Подпись к ячейке</figcaption><div><img src="https://invalid.test/private.png" '
        'alt="Утраченный снимок"></div><figcaption>Подпись недоступного снимка</figcaption></figure></td></tr>'
        '<tr><td><img src="/media/previews/figure.png" alt="Обычная ячейка"></td><td>Архив</td></tr></table>'
        '<div><div><img src="/media/previews/figure.png" alt="Вложенный контейнер"></div></div>'
        '<p><a href="../people/17">Относительная ссылка</a> <a href="#missing">Читаемый текст без цели</a> '
        '<a href="file:///not-allowed">Локальная схема</a> <a href="//not-allowed.test/a">Сетевая схема</a></p>'
    )
    return article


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


    def test_nested_docx_media_structure_and_safe_legacy_bookmarks(self):
        article = complex_fixture()
        raw = render_docx(article)
        document = Document(BytesIO(raw))
        self.assertEqual(7, len(document.inline_shapes))
        cell = document.tables[0].cell(1, 0)
        self.assertIs(cell._tc, document.tables[0].cell(1, 1)._tc)
        self.assertEqual("Самостоятельный абзац A", cell.paragraphs[0].text)
        self.assertIn("Самостоятельный абзац B", cell.paragraphs[1].text)
        cell.paragraphs[1].add_run(" Редактируется.")
        out = BytesIO()
        document.save(out)
        self.assertIn("Редактируется.", Document(BytesIO(out.getvalue())).tables[0].cell(1, 0).text)
        with ZipFile(BytesIO(raw)) as archive:
            xml = archive.read("word/document.xml").decode()
            relationships = archive.read("word/_rels/document.xml.rels").decode()
        self.assertLess(xml.index("ДОИЗОБРАЖЕНИЯ"), xml.index("Между словами"))
        self.assertLess(xml.index("Между словами"), xml.index("ПОСЛЕИЗОБРАЖЕНИЯ"))
        self.assertLess(xml.index("Вложенный пункт"), xml.index("Продолжение списка"))
        self.assertIn("Изображение недоступно: Утраченный снимок", xml)
        self.assertIn("Подпись недоступного снимка", xml)
        self.assertEqual(2, xml.count('w:name="html_'))
        self.assertEqual(2, xml.count('w:anchor="html_'))
        self.assertEqual(1, xml.count('w:name="note_1"'))
        self.assertIn('w:anchor="note_1"', xml)
        self.assertNotIn('w:anchor="missing"', xml)
        self.assertIn("Читаемый текст без цели", xml)
        self.assertIn('Target="https://example.test/people/17"', relationships)
        self.assertNotIn("not-allowed", relationships)
        self.assertNotIn("invalid.test", relationships)

    @unittest.skipUnless(Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file(), "fonts-dejavu-core")
    def test_nested_pdf_media_text_order_and_internal_destinations(self):
        raw = render_pdf(complex_fixture())
        self.assertGreaterEqual(raw.count(b"/Dest ["), 4)
        self.assertIn(b"https://example.test/people/17", raw)
        self.assertNotIn(b"file://", raw)
        self.assertNotIn(b"not-allowed.test", raw)
        self.assertNotIn(b"invalid.test", raw)
        if shutil.which("pdfimages"):
            report = subprocess.check_output(["pdfimages", "-list", "-"], input=raw, timeout=10).decode()
            self.assertEqual(7, len([line for line in report.splitlines() if
                                      len(line.split()) >= 3 and line.split()[2] == "image"]))
        if shutil.which("pdftotext"):
            extracted = subprocess.check_output(["pdftotext", "-", "-"], input=raw, timeout=10).decode()
            for before, after in (
                ("ДОИЗОБРАЖЕНИЯ", "ПОСЛЕИЗОБРАЖЕНИЯ"),
                ("Вложенный пункт", "Продолжение списка"),
                ("Самостоятельный абзац A", "Самостоятельный абзац B"),
                ("Изображение недоступно: Утраченный снимок", "Подпись недоступного снимка"),
            ):
                self.assertLess(extracted.index(before), extracted.index(after))
            self.assertIn("Читаемый текст без цели", extracted)

    def test_anchor_sanitizer_is_export_only_and_rejects_malformed_values(self):
        raw = ('<p id="пример-1"><a name="ref1" onclick="unsafe()" href="#пример-1">Текст</a>'
               '<a id="wrong id" href="javascript:unsafe()">Только текст</a></p>')
        export = sanitize_rich_html(raw, preserve_anchors=True)
        self.assertIn('id="пример-1"', export)
        self.assertIn('name="ref1"', export)
        self.assertIn('href="#пример-1"', export)
        for rejected in ("wrong id", "onclick", "javascript:"):
            self.assertNotIn(rejected, export)
        public = sanitize_rich_html(raw)
        self.assertNotIn('id="пример-1"', public)
        self.assertNotIn('name="ref1"', public)


    @unittest.skipUnless(Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file(), "fonts-dejavu-core")
    def test_pdf_unrenderable_legacy_destination_does_not_break_export(self):
        article = fixture()
        article.notes, article.bibliography, article.cover_url = (), (), None
        article.html = ('<p><a href="#removed">Текст ссылки</a></p>'
                        '<ul><a name="removed"></a><li>Пункт</li></ul>')
        raw = render_pdf(article)
        self.assertNotIn(b"/Dest [", raw)
        if shutil.which("pdftotext"):
            extracted = subprocess.check_output(["pdftotext", "-", "-"], input=raw, timeout=10).decode()
            self.assertIn("Текст ссылки", extracted)
            self.assertIn("Пункт", extracted)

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
