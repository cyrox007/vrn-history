import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from flask import Flask

from services.indexnow import indexnow_key_url, notify_indexnow
from setting import config
from views.public.SEO import router as seo_router


class IndexNowServiceTests(unittest.TestCase):
    def test_disabled_without_key(self):
        with patch.object(config, "INDEXNOW_KEY", ""):
            self.assertIsNone(indexnow_key_url())
            with patch("services.indexnow.requests.post") as post:
                self.assertIsNone(
                    notify_indexnow(["https://genealogiya-i-cerkov.ru/article/test"])
                )
                post.assert_not_called()

    def test_posts_only_canonical_urls_with_root_key_location(self):
        response = MagicMock(status_code=200)
        with (
            patch.object(config, "INDEXNOW_KEY", "SeoIndexNow-12345678"),
            patch.object(
                config, "PUBLIC_BASE_URL", "https://genealogiya-i-cerkov.ru"
            ),
            patch.object(config, "INDEXNOW_ENDPOINT", "https://yandex.com/indexnow"),
            patch.object(config, "INDEXNOW_TIMEOUT_SECONDS", 2.0),
            patch("services.indexnow.requests.post", return_value=response) as post,
        ):
            status = notify_indexnow(
                [
                    "https://genealogiya-i-cerkov.ru/protoierei/test",
                    "https://genealogiya-i-cerkov.ru/protoierei/test",
                    "https://example.org/not-ours",
                ]
            )

        self.assertEqual(status, 200)
        post.assert_called_once()
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 2.0)
        self.assertEqual(
            kwargs["json"],
            {
                "host": "genealogiya-i-cerkov.ru",
                "key": "SeoIndexNow-12345678",
                "keyLocation": (
                    "https://genealogiya-i-cerkov.ru/"
                    "SeoIndexNow-12345678.txt"
                ),
                "urlList": [
                    "https://genealogiya-i-cerkov.ru/protoierei/test"
                ],
            },
        )

    def test_network_failure_does_not_escape_editorial_flow(self):
        with (
            patch.object(config, "INDEXNOW_KEY", "SeoIndexNow-12345678"),
            patch.object(
                config, "PUBLIC_BASE_URL", "https://genealogiya-i-cerkov.ru"
            ),
            patch(
                "services.indexnow.requests.post",
                side_effect=requests.RequestException("offline"),
            ),
        ):
            self.assertIsNone(
                notify_indexnow(
                    ["https://genealogiya-i-cerkov.ru/protoierei/test"]
                )
            )


class IndexNowKeyRouteTests(unittest.TestCase):
    def test_configured_key_is_served_as_plain_text_and_not_indexed(self):
        key = "SeoIndexNow-12345678"
        app = Flask(__name__)
        with patch.object(config, "INDEXNOW_KEY", key):
            seo_router.install(app)
            response = app.test_client().get(f"/{key}.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), key)
        self.assertTrue(response.content_type.startswith("text/plain"))
        self.assertEqual(
            response.headers.get("X-Robots-Tag"),
            "noindex, nofollow",
        )


class IndexNowEditorialHookTests(unittest.TestCase):
    def test_article_writes_notify_only_after_persistence_points(self):
        source = Path("views/dashboard/articles/views.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            'notify_indexnow([article_public_url(new_article)])',
            source,
        )
        self.assertIn("([previous_public_url] if previous_public_url else [])", source)
        self.assertIn(
            "_post_commit_operation(notify_indexnow, [previous_public_url] if previous_public_url else [])",
            source,
        )


if __name__ == "__main__":
    unittest.main()

