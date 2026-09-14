import fnmatch
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.admin_live_state import list_live_state, save_live_state
from setting import config

ROOT = Path(__file__).resolve().parents[1]


class FakeRedis:
    def __init__(self):
        self.values = {}

    @staticmethod
    def _key(key):
        return key.decode("utf-8") if isinstance(key, bytes) else str(key)

    def setex(self, key, ttl, value):
        self.values[self._key(key)] = value.encode("utf-8") if isinstance(value, str) else value
        return True

    def get(self, key):
        return self.values.get(self._key(key))

    def scan_iter(self, match=None, count=None):
        pattern = match or "*"
        for key in list(self.values):
            if fnmatch.fnmatch(key, pattern):
                yield key.encode("utf-8")


class AdminLiveNavigationRuntimeTests(unittest.TestCase):
    def test_same_browser_tab_replaces_article_context_after_navigation(self):
        redis = FakeRedis()
        user = SimpleNamespace(id=17, username="editor", user_data={})

        with patch.object(config, "redis", redis):
            save_live_state(
                user,
                "physical-tab-aaaaaaaa",
                "/x321/dashboard/article/10/edit",
                resource_type="article",
                resource_id=10,
                resource_title="Статья 10",
                page_instance_id="article-page-aaaaaaaa",
            )
            save_live_state(
                user,
                "physical-tab-aaaaaaaa",
                "/x321/dashboard",
                resource_type="admin-page",
                resource_title="Аналитика",
                page_instance_id="dashboard-page-bbbbbbbb",
            )
            items = list_live_state()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tab_id"], "physical-tab-aaaaaaaa")
        self.assertEqual(items[0]["resource_type"], "admin-page")
        self.assertIsNone(items[0]["resource_id"])
        self.assertEqual(items[0]["resource_title"], "Аналитика")
        self.assertEqual(items[0]["page_instance_id"], "dashboard-page-bbbbbbbb")


class AdminLiveNavigationStaticTests(unittest.TestCase):
    def test_presence_identity_survives_navigation_and_duplicate_tabs_are_claimed(self):
        live = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")

        self.assertIn("storedPresenceId() || randomId()", live)
        self.assertIn("const presenceChannelName = 'admin-live-presence-claim'", live)
        self.assertIn("new BroadcastChannel(presenceChannelName)", live)
        self.assertIn("message.type === 'probe'", live)
        self.assertIn("message.type === 'occupied'", live)
        self.assertIn("candidate = randomId()", live)
        self.assertIn("presenceId = await claimPresenceId()", live)
        self.assertIn("await ping()", live)
        self.assertNotIn("navigation?.type === 'reload'", live)


if __name__ == "__main__":
    unittest.main()
