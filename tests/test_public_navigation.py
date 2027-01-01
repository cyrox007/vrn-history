"""The public header must expose the same canonical routes in both menus."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from bs4 import BeautifulSoup
from flask import Flask, render_template


class PublicNavigationTests(unittest.TestCase):
    def test_drawer_routes_match_desktop_and_preserve_nested_categories(self):
        root = Path(__file__).resolve().parents[1]
        app = Flask(__name__, template_folder=str(root / "templates"))
        routes = {
            "home": "/", "alphabetical": "/alphabetical_list",
            "historical_map": "/map", "source_catalog": "/sources/",
            "dictionary_catalog": "/dictionary/", "calendar": "/calendar/",
            "search": "/search", "articles_by_category": "/category/<category_slug>",
        }
        for endpoint, route in routes.items():
            app.add_url_rule(route, endpoint="public." + endpoint, view_func=lambda **kw: "")
        nested = SimpleNamespace(
            category=SimpleNamespace(name="Подрубрика", slug="child"), children=[]
        )
        parent = SimpleNamespace(
            category=SimpleNamespace(name="Рубрика", slug="parent"), children=[nested]
        )
        with app.test_request_context("/"):
            html = render_template(
                "public/^shared/header/index.html", nav_categories=[parent],
            )
        doc = BeautifulSoup(html, "html.parser")
        drawer = doc.select_one("#floating-categories")
        sections = doc.select_one("#mobile-sections")
        primary = [(a.select_one("span").get_text(strip=True), a["href"]) for a in sections.select(".sections-links a")]
        desktop = [(a.get_text(strip=True), a["href"]) for a in doc.select(".top-nav a")]
        self.assertEqual(primary, desktop[4:])
        self.assertEqual([href for _, href in desktop], [
            "/", "/#latest-articles-title", "/alphabetical_list", "/map",
            "/sources/", "/dictionary/", "/calendar/",
        ])
        self.assertEqual(
            [a["href"] for a in drawer.select(".category-tree a")],
            ["/category/parent", "/category/child"],
        )
        self.assertEqual(len(drawer.select('a[href="/dictionary/"]')), 0)
        self.assertEqual(len(drawer.select('a[href="/calendar/"]')), 0)
        self.assertEqual(drawer["aria-hidden"], "true")
        self.assertTrue(drawer.has_attr("inert"))
        self.assertEqual(drawer["role"], "dialog")
        self.assertEqual(drawer["aria-modal"], "true")
        self.assertIsNotNone(drawer.select_one("nav.categories-content"))
        self.assertEqual(doc.select_one("#categories-backdrop")["aria-hidden"], "true")
        self.assertEqual(doc.select_one("#burger_btn")["aria-controls"], sections["id"])
        self.assertEqual(doc.select_one("#desktop-menu-btn")["aria-controls"], drawer["id"])
        self.assertEqual(len(doc.select(".top-nav--item")), 8)
        self.assertEqual(len(doc.select(".top-nav svg[aria-hidden=true]")), 8)
        self.assertEqual(doc.select_one(".header__logo")["src"], "/static/icons/android-chrome-192x192.png?v=3")
        bottom = doc.select_one(".mobile-nav")
        self.assertEqual([(a.get_text(strip=True), a["href"]) for a in bottom.select("a")], [
            ("Главная", "/"), ("Статьи", "/#latest-articles-title"),
            ("Указатель", "/alphabetical_list"), ("Карта", "/map"),
        ])
        self.assertEqual(bottom.select_one("button").get_text(strip=True), "Ещё")
        self.assertEqual([a["href"] for a in bottom.select("a")] + [href for _, href in primary],
                         [href for _, href in desktop])
        toggle = sections.select_one("#sections-categories-btn")
        self.assertEqual(toggle["aria-controls"], drawer["id"])
        self.assertEqual(toggle["aria-haspopup"], "dialog")
        self.assertTrue(sections.has_attr("inert"))
        self.assertEqual(sections["role"], "dialog")
        self.assertEqual(sections["aria-hidden"], "true")
        self.assertIsNone(sections.select_one(".category-tree"))
        self.assertEqual(len(sections.select(".sections-links a")), 3)
        self.assertEqual(len(bottom.select("svg[aria-hidden=true]")), 5)
        form = doc.select_one("form#search-form")
        self.assertEqual((form["action"], form["method"]), ("/search", "get"))
        self.assertEqual(form.select_one("#search-input")["name"], "q")
        self.assertEqual(form.select_one("button[type=submit]").get_text(strip=True), "Найти")
