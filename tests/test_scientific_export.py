"""Scientific projection, structured exports and independent parser round trips."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from importlib.util import find_spec
from io import StringIO
import unittest
from threading import Barrier
from unittest.mock import patch
from uuid import UUID

from schemas.content import ArticleCitationSchema, ArticleSchema, ArticleSourceSchema, AuthorSchema
from services.article_footnotes import render_article_footnotes
from services.scientific_export import (
    ExportLimitError, article_bibliography_export, prepare_article_export,
    public_source_bibliography_export,
)


URL = "https://example.test/articles/istorija/"
DATE = date(2026, 12, 21)


def article(**overrides):
    data = dict(id=14, slug="istorija", content="<p>Исторія. Старое <sup>1</sup> примѣчаніе.</p>",
                title="Исторія прихода", created_at=datetime(1901, 4, 17), status="published")
    return ArticleSchema(**(data | overrides))


def source(id, **overrides):
    data = dict(id=id, title="Вѣдомости", source_type="publication", publication="Епархиальные ведомости",
                publication_year=1901, issue="№ 17. Ч. офиц.", url="https://example.test/Scan")
    return ArticleSourceSchema(**(data | overrides))


def citation(number, src, pages, note=None):
    return ArticleCitationSchema(citation_key=str(UUID(int=number)), source=src, pages=pages,
                                 quote="Цитата ѣ", note=note)


def marker(cit):
    return f'<sup data-citation-key="{cit.citation_key}">[]</sup>'


class ScientificExportTests(unittest.TestCase):
    def mixed_article(self):
        journal = source(22)
        other = source(23, issue="№ 17. Ч. неофиц.")
        archive = source(24, title="Архив", source_type=None, publication=None, publication_year=None,
                         issue=None, archive_code="ГАВО. Ф. 1. Оп. 2. Д. 7", pages="л. 4 об.", url=None)
        a = citation(1, journal, "314", "Примечание\nк листу")
        b = citation(2, journal, "315–317")
        c = citation(3, other, "12–15")
        mixed = article(
            content=f"<p>{marker(b)} {marker(a)} {marker(b)} {marker(c)} <sup>1</sup></p>",
            citations=(a, b, c), sources=(archive,),
            author=AuthorSchema(user_data=dict(firstname="Иван", middlename="Иванович", surname="Петров")),
        )
        return mixed

    def test_detached_projection_matches_display_for_old_and_mixed_articles(self):
        old = prepare_article_export(article(), URL, generated_on=DATE)
        self.assertIn("Старое <sup>1</sup> примѣчаніе", old.html)
        self.assertEqual("", old.author)
        self.assertEqual((), old.notes)
        self.assertEqual((), old.bibliography)

        mixed = self.mixed_article()
        original = mixed.model_dump()
        export = prepare_article_export(mixed, URL, generated_on=DATE)
        rendered = render_article_footnotes(mixed)[1]
        self.assertEqual(original, mixed.model_dump())
        self.assertEqual([x["number"] for x in rendered], [x.number for x in export.notes])
        self.assertEqual(["315–317", "314", "12–15"], [note.pages for note in export.notes])
        self.assertEqual(3, len(export.bibliography))
        self.assertEqual(2, len(next(group for group in export.bibliography if group.key == "vrn-source-22").locators))
        self.assertIn("Иван Иванович Петров", export.author)
        self.assertIn("Цитата ѣ", export.notes[0].quote)

    def test_hundred_footnotes_keep_numbers_and_one_bibliography(self):
        refs = tuple(citation(i, source(22), str(i)) for i in range(1, 101))
        material = article(content="<p>" + "".join(map(marker, refs[::-1])) + "</p>", citations=refs)
        export = prepare_article_export(material, URL, generated_on=DATE)
        self.assertEqual(list(range(1, 101)), [item.number for item in export.notes])
        self.assertEqual("100", export.notes[0].pages)
        self.assertEqual(1, len(export.bibliography))
        self.assertEqual(100, len(export.bibliography[0].locators))

    def test_keys_do_not_depend_on_list_order_and_titles_do_not_merge_identity(self):
        material = self.mixed_article()
        obj = prepare_article_export(material, URL, generated_on=DATE)
        flipped = material.model_copy(update={"citations": material.citations[::-1], "sources": material.sources[::-1]})
        reversed_obj = prepare_article_export(flipped, URL, generated_on=DATE)
        self.assertEqual({group.key for group in obj.bibliography}, {group.key for group in reversed_obj.bibliography})
        self.assertEqual(3, len({group.key for group in obj.bibliography}))

    def test_limits_and_nonpublic_article(self):
        with self.assertRaises(ValueError):
            prepare_article_export(article(status="draft"), URL)
        with patch("services.scientific_export.MAX_EXPORT_HTML_BYTES", 8), self.assertRaises(ExportLimitError):
            prepare_article_export(article(), URL)
        prepared = prepare_article_export(article(), URL)
        with patch("services.scientific_export.MAX_BIBLIOGRAPHY_BYTES", 8), self.assertRaises(ExportLimitError):
            article_bibliography_export(prepared, "ris")

    def test_concurrent_projections_keep_independent_document_content(self):
        def prepare(content):
            start.wait(timeout=5)
            return prepare_article_export(article(content=content), URL).html

        inputs = [
            (f"<p><strong>Материал {i} </strong><em>Примечание {i}</em></p>" * 250)
            for i in range(4)
        ]
        start = Barrier(len(inputs))
        with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
            self.assertEqual(inputs, list(pool.map(prepare, inputs)))

    def test_utf8_literal_structure_and_archive_identifier(self):
        payload = dict(id=4, title='Архив {фонд} \\ знак & % # _ $ ^ ~ " ѣ',
                       source_type="archive", reference="Архив.", archive_code="ГАВО. Д. 7\nСтрока описи")
        bib = public_source_bibliography_export(payload, "bibtex").decode()
        ris = public_source_bibliography_export(payload, "ris").decode()
        self.assertTrue(bib.startswith("@misc{vrn-source-4,"))
        self.assertTrue(ris.startswith("TY  - GEN\n"))
        self.assertEqual(1, ris.splitlines().count("ER  -"))
        self.assertIn(r"\textbraceleft{}фонд\textbraceright{}", bib)
        self.assertIn(r"\textbackslash{} знак \& \%", bib)
        self.assertIn("ГАВО. Д. 7 Строка описи", ris)
        self.assertIn("ГАВО. Д. 7 Строка описи", bib)

    @unittest.skipUnless(find_spec("bibtexparser") and find_spec("rispy"),
                         "requires independent bibliography parsers")
    def test_independent_bibtex_and_ris_parsers(self):
        import bibtexparser
        import rispy

        export = prepare_article_export(self.mixed_article(), URL, generated_on=DATE)
        bib = bibtexparser.loads(article_bibliography_export(export, "bib", sources=True).decode())
        ris = rispy.load(StringIO(article_bibliography_export(export, "ris", sources=True).decode()))
        self.assertEqual(3, len(bib.entries))
        self.assertEqual(3, len(ris))
        by_key = {entry["ID"]: entry for entry in bib.entries}
        self.assertEqual("1901", by_key["vrn-source-22"]["year"])
        self.assertEqual("№ 17. Ч. офиц.", by_key["vrn-source-22"]["number"])
        self.assertIn("314", by_key["vrn-source-22"]["pages"])
        self.assertIn("315–317", by_key["vrn-source-22"]["pages"])
        self.assertTrue(any("ГАВО. Ф. 1." in str(entry) for entry in ris))
        self.assertTrue(any("Цитируемые страницы/листы: С. 314; С. 315–317" in str(entry) for entry in ris))
        bib_article = bibtexparser.loads(article_bibliography_export(export, "bib").decode()).entries[0]
        self.assertEqual("vrn-article-14", bib_article["ID"])
        self.assertEqual("Исторія прихода", bib_article["title"])
        self.assertEqual("2026-12-21", bib_article["urldate"])
        self.assertEqual(1, len(rispy.load(StringIO(article_bibliography_export(export, "ris").decode()))))
