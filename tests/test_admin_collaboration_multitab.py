import fnmatch
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.admin_live_state import list_live_state, save_live_state
from setting import config
from views.dashboard.articles.autosave_v2 import _draft_key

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


class AdminCollaborationMultitabRuntimeTests(unittest.TestCase):
    def test_new_article_drafts_are_isolated_by_tab_token(self):
        first = _draft_key(17, draft_token="tab-draft-aaaaaaaa")
        second = _draft_key(17, draft_token="tab-draft-bbbbbbbb")
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith(":17:new:tab-draft-aaaaaaaa"))
        self.assertTrue(second.endswith(":17:new:tab-draft-bbbbbbbb"))

    def test_existing_article_draft_remains_shared_per_user_and_article(self):
        first = _draft_key(17, article_id=91, draft_token="ignored-one")
        second = _draft_key(17, article_id=91, draft_token="ignored-two")
        self.assertEqual(first, second)
        self.assertTrue(first.endswith(":17:article:91"))

    def test_live_state_keeps_multiple_tabs_for_one_user(self):
        redis = FakeRedis()
        user = SimpleNamespace(
            id=17,
            username="editor",
            user_data={"firstname": "Иван", "surname": "Редактор"},
        )
        with patch.object(config, "redis", redis):
            save_live_state(
                user,
                "tab-aaaaaaaa",
                "/article/10/edit",
                resource_type="article",
                resource_id=10,
                resource_title="Статья 10",
            )
            save_live_state(
                user,
                "tab-bbbbbbbb",
                "/article/20/edit",
                resource_type="article",
                resource_id=20,
                resource_title="Статья 20",
            )
            items = list_live_state()
        self.assertEqual(len(items), 2)
        self.assertEqual({item["tab_id"] for item in items}, {"tab-aaaaaaaa", "tab-bbbbbbbb"})
        self.assertEqual({item["resource_id"] for item in items}, {10, 20})
        self.assertEqual({item["user_id"] for item in items}, {17})


class AdminCollaborationMultitabStaticTests(unittest.TestCase):
    def test_new_article_token_is_scoped_to_browser_tab(self):
        autosave = (ROOT / "static/js/article-autosave.js").read_text(encoding="utf-8")
        self.assertIn("sessionStorage.getItem(tokenKey)", autosave)
        self.assertIn("sessionStorage.setItem(tokenKey, draftToken)", autosave)
        self.assertIn("sessionStorage.removeItem(tokenKey)", autosave)
        self.assertNotIn("localStorage.getItem(tokenKey)", autosave)
        self.assertNotIn("localStorage.setItem(tokenKey, draftToken)", autosave)

    def test_live_widget_groups_tabs_under_each_user(self):
        live = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")
        self.assertIn("function groupByUser(items)", live)
        self.assertIn("const users = new Map()", live)
        self.assertIn("user.resources.some", live)
        self.assertIn("resources.slice(0, 4)", live)
        self.assertIn("users.forEach", live)
        self.assertIn("admin-live-user__resources", live)


if __name__ == "__main__":
    unittest.main()
