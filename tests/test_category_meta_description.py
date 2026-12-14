"""Render category SEO blocks with the real template and minimal layout."""
import json
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape
from utils.seo import category_description_text, category_is_indexable


class SeoParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            self.meta[attrs.get("name") or attrs.get("property")] = attrs.get("content")


class CategoryMetaDescriptionTests(unittest.TestCase):
    def render_description(self, raw_description, page=1):
        root = Path(__file__).resolve().parents[1] / "templates"
        env = Environment(
            loader=ChoiceLoader([
                DictLoader({
                    "public/^core/base.html": (
                        '<meta name="description" content="{% block meta_description %}{% endblock %}">'
                        '{% block meta %}{% endblock %}{% block microschema %}{% endblock %}'
                    ),
                    "public/^macros/article/index.html": "",
                    "public/^macros/breadcrumbs/index.html": (
                        "{% macro render_breadcrumbs_jsonld(breadcrumbs, url) %}{% endmacro %}"
                    ),
                }),
                FileSystemLoader(root),
            ]),
            autoescape=select_autoescape(["html"]),
        )
        env.globals.update(
            public_url_for=lambda endpoint, **kwargs: "https://example.org/category/test",
            category_description_text=category_description_text,
            category_is_indexable=category_is_indexable,
            article_public_url=lambda article: "https://example.org/article/test",
        )
        html = env.get_template("public/articles/list.html").render(
            category=SimpleNamespace(name="Иереи", slug="test", description=raw_description),
            page=page, pages=2, articles=[], subcategories=[], breadcrumbs=[],
        )
        parser = SeoParser()
        parser.feed(html)
        schema_text = html.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
        schema = json.loads(schema_text)
        self.assertEqual(parser.meta["description"], parser.meta["og:description"])
        self.assertEqual(parser.meta["description"], schema["description"])
        return parser.meta["description"]

    def test_empty_editor_content_uses_default(self):
        for value in (None, "", "   ", "\n\t", "<p><br></p>", "<p> </p>", "<p>&nbsp;</p>", "<p>&#160;\u00a0</p>", "<!-- пусто -->"):
            with self.subTest(value=value):
                self.assertEqual(self.render_description(value), "Список статей по категории Иереи")

    def test_visible_description_is_preserved_without_markup(self):
        self.assertEqual(
            self.render_description(' <p>История &quot;духовенства&quot;</p> '),
            'История "духовенства"',
        )

    def test_fallback_keeps_pagination_suffix(self):
        self.assertEqual(
            self.render_description("<p><br></p>", page=2),
            "Список статей по категории Иереи (страница 2)",
        )


if __name__ == "__main__":
    unittest.main()

