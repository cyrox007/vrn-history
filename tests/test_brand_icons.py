"""The approved brand artwork serves every active and compatibility icon URL."""
from io import BytesIO
import json
from urllib.parse import urlsplit
import unittest

from bs4 import BeautifulSoup
from PIL import Image

from components.models import Article
from setting import config
import test_public_routes_runtime as fixtures


class BrandIconTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.PublicRouteRuntimeTests()
        self.fx.setUpClass()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)

    def get_bytes(self, path, mimetypes):
        with self.fx._get(path) as response:
            self.assertEqual(200, response.status_code, path)
            self.assertIn(response.mimetype, mimetypes, path)
            return response.data

    def png(self, path, size):
        data = self.get_bytes(path, {"image/png"})
        with Image.open(BytesIO(data)) as decoded:
            self.assertEqual("PNG", decoded.format, path)
            self.assertEqual((size, size), decoded.size, path)
            decoded.load()
            return data, decoded.convert("RGBA")

    def test_platform_and_compatibility_icons_decode_to_approved_art(self):
        prefix = "/static/icons/"
        approved = {}
        for size in (16, 32, 64):
            filename = f"favicon-v2-{size}x{size}.png"
            data, approved[size] = self.png(prefix + filename + "?v=3", size)
            self.assertEqual(data, self.get_bytes(prefix + filename, {"image/png"}))
            self.assertEqual(data, self.get_bytes(prefix + f"favicon-{size}x{size}.png", {"image/png"}))

        for filename, size in (("apple-touch-icon.png", 180),
                               ("android-chrome-192x192.png", 192),
                               ("android-chrome-512x512.png", 512)):
            with self.subTest(filename=filename):
                data, icon = self.png(prefix + filename + "?v=3", size)
                self.assertEqual(data, self.get_bytes(prefix + filename, {"image/png"}))
                expected = approved[64].resize((size, size), Image.Resampling.LANCZOS)
                self.assertEqual(expected.tobytes(), icon.tobytes())

        mimetypes = {"image/x-icon", "image/vnd.microsoft.icon"}
        ico = self.get_bytes(prefix + "favicon-v2.ico?v=3", mimetypes)
        for path in ("/favicon.ico", prefix + "favicon.ico", prefix + "favicon-v2.ico"):
            self.assertEqual(ico, self.get_bytes(path, mimetypes))
        approved[48] = approved[64].resize((48, 48), Image.Resampling.LANCZOS)
        with Image.open(BytesIO(ico)) as decoded:
            self.assertEqual("ICO", decoded.format)
            self.assertEqual({(n, n) for n in approved}, decoded.ico.sizes())
            for size, expected in approved.items():
                with self.subTest(ico_size=size):
                    actual = decoded.ico.getimage((size, size))
                    actual.load()
                    self.assertEqual(expected.tobytes(), actual.convert("RGBA").tobytes())

    def test_manifest_identity_and_html_favicon_and_seo_paths(self):
        path = "/static/icons/site.webmanifest"
        mime = {"application/manifest+json", "application/json"}
        data = self.get_bytes(path + "?v=3", mime)
        self.assertEqual(data, self.get_bytes(path, mime))
        manifest = json.loads(data)
        self.assertEqual(("/offline/", "/offline/", "/", "standalone"),
                         tuple(manifest[k] for k in ("id", "start_url", "scope", "display")))
        self.assertEqual({"192x192", "512x512"}, {i["sizes"] for i in manifest["icons"]})
        for icon in manifest["icons"]:
            self.assertEqual("image/png", icon["type"])
            self.assertEqual("v=3", urlsplit(icon["src"]).query)
            self.png(icon["src"], int(icon["sizes"].split("x")[0]))

        expected = {"/static/icons/" + name + "?v=3" for name in (
            "favicon-v2.ico", "favicon-v2-16x16.png", "favicon-v2-32x32.png", "favicon-v2-64x64.png")}
        admin_path = config.ADMIN_ROUTE_PREFIX.rstrip("/") + "/login"
        article_path = self.fx._url("public.article_detail_with_category",
                                    category_slug=self.fx.category.slug, article_slug=self.fx.article.slug)
        routes = ("/", "/offline/", admin_path, article_path,
                  self.fx._url("public.articles_by_category", category_slug=self.fx.category.slug),
                  self.fx._url("public.alphabetical"))
        brand = self.fx.base_url.rstrip("/") + "/static/icons/android-chrome-512x512.png?v=3"
        for route in routes:
            with self.subTest(route=route):
                with self.fx._get(route) as response:
                    self.assertEqual(200, response.status_code)
                    soup = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(expected, {n["href"] for n in soup.select('link[rel="icon"]')})
                self.assertEqual("/static/icons/apple-touch-icon.png?v=3",
                                 soup.select_one('link[rel="apple-touch-icon"]')["href"])
                if route != admin_path:
                    self.assertEqual(path + "?v=3", soup.select_one('link[rel="manifest"]')["href"])
                if route not in (admin_path, "/offline/"):
                    self.assertEqual(brand, soup.select_one('meta[property="og:image"]')["content"])
                    self.assertEqual(brand, soup.select_one('meta[name="twitter:image"]')["content"])

        # A real article cover continues to win over the generic fallback.
        self.fx.db.get(Article, self.fx.article.id).preview_image = "synthetic-preview.png"
        self.fx.db.commit()
        with self.fx._get(article_path) as response:
            self.assertEqual(200, response.status_code)
            soup = BeautifulSoup(response.data, "html.parser")
            self.assertTrue(soup.select_one('meta[property="og:image"]')["content"].endswith(
                "/media/previews/synthetic-preview.png"))
            self.assertIn(brand, response.get_data(as_text=True))  # Publisher logo, not article cover.
