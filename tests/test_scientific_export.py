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
        self.assertTrue(all("pages" not in entry for entry in bib.entries))
        self.assertIn("С. 314 — Примечание к листу", by_key["vrn-source-22"]["note"])
        self.assertIn("С. 315–317", by_key["vrn-source-22"]["note"])
        self.assertTrue(any("ГАВО. Ф. 1." in str(entry) for entry in ris))
        self.assertTrue(all("start_page" not in entry and "end_page" not in entry for entry in ris))
        ris_journal = next(entry for entry in ris if entry["id"] == "vrn-source-22")
        self.assertIn("С. 314 — Примечание к листу", " ".join(ris_journal["notes"]))
        self.assertIn("С. 315–317", " ".join(ris_journal["notes"]))
        bib_article = bibtexparser.loads(article_bibliography_export(export, "bib").decode()).entries[0]
        self.assertEqual("vrn-article-14", bib_article["ID"])
        self.assertEqual("Исторія прихода", bib_article["title"])
        self.assertEqual("2026-12-21", bib_article["urldate"])
        self.assertEqual(1, len(rispy.load(StringIO(article_bibliography_export(export, "ris").decode()))))

    @unittest.skipUnless(find_spec("bibtexparser") and find_spec("rispy"),
                         "requires independent bibliography parsers")
    def test_independent_parsers_preserve_structured_people_and_names_without_family(self):
        import bibtexparser
        from bibtexparser.customization import splitname
        import rispy

        cases = (
            (dict(firstname="Александр", middlename="Иванович", surname="Петров"),
             ["Петров"], ["Александр", "Иванович"], "Петров, Александр Иванович", None),
            (dict(firstname="Александр", middlename="Иванович", surname="Петров", church_rank="priest"),
             ["Петров"], ["Александр", "Иванович"], "Петров, Александр Иванович", "Церковный сан: иер."),
            (dict(firstname="Иоанн", surname="Иванов", is_monk=True, church_rank="archimandrite"),
             ["Иванов"], ["Иоанн"], "Иванов, Иоанн", "Монашеское имя: Иоанн (Иванов); Церковный сан: архим."),
            (dict(firstname="Александр", surname="Петров"), ["Петров"], ["Александр"], "Петров, Александр", None),
            (dict(firstname="Феофан", is_monk=True), [], ["Феофан"], ", Феофан", "Монашеское имя: Феофан"),
            (dict(firstname="Александр", middlename="Иванович"), [], ["Александр", "Иванович"], ", Александр Иванович", None),
        )
        for profile, family, given, ris_value, note in cases:
            with self.subTest(profile=profile):
                obj = prepare_article_export(article(author=AuthorSchema(user_data=profile)), URL, generated_on=DATE)
                bib = bibtexparser.loads(article_bibliography_export(obj, "bib").decode()).entries[0]
                ris = rispy.load(StringIO(article_bibliography_export(obj, "ris").decode()))[0]
                self.assertEqual(family, splitname(bib["author"])["last"])
                self.assertEqual(given, splitname(bib["author"])["first"])
                self.assertEqual([ris_value], ris["authors"])
                if note is not None:
                    self.assertEqual(note, bib["note"])
                    self.assertEqual([note], ris["notes"])
                else:
                    self.assertNotIn("note", bib)
                    self.assertNotIn("notes", ris)

        # A rank or an unknown organization key is not a name in the public profile.
        for profile in (None, AuthorSchema(user_data={"church_rank": "priest"}),
                        AuthorSchema(user_data={"organization": "Не автор"})):
            with self.subTest(profile=profile):
                obj = prepare_article_export(article(author=profile), URL, generated_on=DATE)
                self.assertNotIn("author", bibtexparser.loads(article_bibliography_export(obj, "bib").decode()).entries[0])
                self.assertNotIn("authors", rispy.load(StringIO(article_bibliography_export(obj, "ris").decode()))[0])

    @unittest.skipUnless(find_spec("bibtexparser") and find_spec("rispy"),
                         "requires independent bibliography parsers")
    def test_locator_notes_bind_to_one_source_without_publication_pagination_or_injection(self):
        import bibtexparser
        import rispy

        periodical = source(22)
        other_issue = source(23, issue="№ 18. Ч. офиц.")
        archive = source(24, title="Архив", source_type="archive", publication=None, publication_year=None,
                         issue=None, archive_code="ГАВО. Ф. 1. Оп. 2. Д. 7", url=None)
        records = (
            citation(1, periodical, "15", "Назначение\nER  -\nTY  - BOOK"),
            citation(2, periodical, "15, 27", "Два раздельных указания"),
            citation(3, periodical, "15–17", "Диапазон цитаты"),
            citation(4, other_issue, "15", "Другой выпуск"),
            citation(5, archive, "Л. 24 об.", "Оборот"),
            citation(6, archive, "Л. 24–26 об.", "Диапазон листов"),
        )
        obj = prepare_article_export(article(citations=records), URL, generated_on=DATE)
        bib = bibtexparser.loads(article_bibliography_export(obj, "bib", sources=True).decode())
        ris = rispy.load(StringIO(article_bibliography_export(obj, "ris", sources=True).decode()))
        for entries, key in ((bib.entries, "ID"), (ris, "id")):
            by_id = {entry[key]: entry for entry in entries}
            self.assertEqual(3, len(entries))
            self.assertEqual({"vrn-source-22", "vrn-source-23", "vrn-source-24"}, set(by_id))
            for entry in entries:
                self.assertTrue({"pages", "start_page", "end_page", "author", "authors"}.isdisjoint(entry))
            notes = lambda entry: entry["note"] if "note" in entry else " ".join(entry["notes"])
            journal_note = notes(by_id["vrn-source-22"])
            self.assertIn("С. 15 — Назначение ER - TY - BOOK", journal_note)
            self.assertIn("С. 15, 27 — Два раздельных указания", journal_note)
            self.assertIn("С. 15–17 — Диапазон цитаты", journal_note)
            self.assertNotIn("Другой выпуск", journal_note)
            archive_note = notes(by_id["vrn-source-24"])
            self.assertIn("ГАВО. Ф. 1. Оп. 2. Д. 7", archive_note)
            self.assertIn("Л. 24 об. — Оборот", archive_note)
            self.assertIn("Л. 24–26 об. — Диапазон листов", archive_note)
