import os
import unittest
from unittest.mock import patch

from setting import Config, env_bool


class ConfigRuntimeTests(unittest.TestCase):
    def test_env_bool_accepts_expected_truthy_values(self):
        for value in ("true", "TRUE", "1", "on", "yes"):
            with self.subTest(value=value), patch.dict(os.environ, {"FLAG": value}):
                self.assertTrue(env_bool("FLAG"))
        for value in ("false", "0", "off", "no", "anything"):
            with self.subTest(value=value), patch.dict(os.environ, {"FLAG": value}):
                self.assertFalse(env_bool("FLAG", True))

    def test_database_url_supports_sync_and_async_drivers(self):
        config = Config()
        with patch.object(config, "DB_USER", "user"), patch.object(config, "DB_PASSWORD", "pass"), \
             patch.object(config, "DB_HOST", "db"), patch.object(config, "DB_PORT", "5433"), \
             patch.object(config, "DB_NAME", "history"):
            self.assertEqual(
                config.database_url(),
                "postgresql://user:pass@db:5433/history",
            )
            self.assertEqual(
                config.database_url(async_mode=True),
                "postgresql+asyncpg://user:pass@db:5433/history",
            )

    def test_allowed_file_is_case_insensitive_and_rejects_missing_extension(self):
        self.assertTrue(Config.allowed_file("photo.JPG"))
        self.assertTrue(Config.allowed_file("cover.webp"))
        self.assertFalse(Config.allowed_file("archive.exe"))
        self.assertFalse(Config.allowed_file("filename"))

    def test_production_requires_strong_secret(self):
        with patch.object(Config, "DEBUG", False), patch.object(Config, "SECRET_KEY", "short"):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
                Config.validate()

    def test_public_base_url_must_be_clean_origin(self):
        strong = "x" * 40
        invalid_urls = (
            "not-a-url",
            "ftp://example.test",
            "https://example.test/path",
            "https://example.test/?query=1",
            "https://example.test/#fragment",
        )
        for value in invalid_urls:
            with self.subTest(value=value), patch.object(Config, "DEBUG", True), \
                 patch.object(Config, "SECRET_KEY", strong), patch.object(Config, "PUBLIC_BASE_URL", value):
                with self.assertRaisesRegex(RuntimeError, "PUBLIC_BASE_URL"):
                    Config.validate()

    def test_production_canonical_origin_requires_https(self):
        with patch.object(Config, "DEBUG", False), patch.object(Config, "SECRET_KEY", "s" * 40), \
             patch.object(Config, "PUBLIC_BASE_URL", "http://example.test"):
            with self.assertRaisesRegex(RuntimeError, "HTTPS"):
                Config.validate()

    def test_valid_development_and_production_configs_pass(self):
        for debug, url in ((True, "http://localhost:5000"), (False, "https://example.test")):
            with self.subTest(debug=debug), patch.object(Config, "DEBUG", debug), \
                 patch.object(Config, "SECRET_KEY", "s" * 40), patch.object(Config, "PUBLIC_BASE_URL", url):
                Config.validate()


if __name__ == "__main__":
    unittest.main()
