"""Публичные исторические ссылки остаются локальными и не подменяют новые сноски."""
import unittest
from types import SimpleNamespace
from uuid import uuid4

from bs4 import BeautifulSoup

from services.article_footnotes import render_article_footnotes


class LegacyPublicAnchorsTests(unittest.TestCase):
    def render(self, html, citations=()):
        body, notes = render_article_footnotes(SimpleNamespace(content=html, citations=citations))
        return BeautifulSoup(str(body), "html.parser"), notes

    def test_only_referenced_local_targets_are_restored(self):
        html = (
            '<a href="#old%3Anote">Вперёд</a><a href="#missing">Нет цели</a>'
            '<a href="https://example.test/x#old:note">Внешняя</a>'
            '<a name="old:note"></a><p id="unreferenced">Чужой ID</p>'
            '<p id="old:note">Повторная цель</p><p id="csrfToken">Коллизия</p>'
        )
        soup, notes = self.render(html)
        target = soup.find("a", string="Вперёд")["href"]
        self.assertTrue(target.startswith("#article-legacy-anchor-"))
        self.assertEqual(len(soup.select(target)), 1)
        self.assertEqual(soup.select_one(target).name, "a")
        self.assertEqual(soup.find("a", string="Нет цели")["href"], "#missing")
        self.assertEqual(soup.find("a", string="Внешняя")["href"], "https://example.test/x#old:note")
        self.assertIsNone(soup.select_one('[name], #unreferenced, #csrfToken'))
        self.assertEqual(notes, [])
        self.assertIn('name="old:note"', html)

    def test_legacy_target_and_native_marker_do_not_share_anchor(self):
        key = str(uuid4())
        citation = SimpleNamespace(citation_key=key, source=SimpleNamespace(
            title="Источники прихода", archive_code="ГАВО. Д. 12", source_type="archive",
            publication=None, publication_year=None, issue=None, url=None,
        ), pages="л. 4", quote=None, note=None)
        soup, notes = self.render(
            f'<p><a href="#footnote-1">Архивная ссылка</a><sup data-citation-key="{key}">[]</sup></p>'
            '<p id="footnote-1">Историческая цель</p>',
            (citation,),
        )
        native = soup.select_one("#footnote-ref-1-1")
        self.assertEqual(native["href"], "#footnote-1")
        old_href = soup.find("a", string="Архивная ссылка")["href"]
        self.assertNotEqual(native["href"], old_href)
        self.assertEqual(soup.select_one(old_href).get_text(), "Историческая цель")
        self.assertIsNone(soup.select_one("#footnote-1"))
        self.assertEqual(notes[0]["number"], 1)
        self.assertEqual(notes[0]["refs"], ["footnote-ref-1-1"])
