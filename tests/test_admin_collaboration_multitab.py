import fnmatch
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.admin_live_state import (
    LIVE_TTL_SECONDS,
    delete_live_state,
    list_live_state,
    save_live_state,
)
from setting import config
from views.dashboard.articles.autosave_v2 import _draft_key

ROOT = Path(__file__).resolve().parents[1]


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    @staticmethod
    def _key(key):
        return key.decode("utf-8") if isinstance(key, bytes) else str(key)

    def setex(self, key, ttl, value):
        key = self._key(key)
        self.values[key] = value.encode("utf-8") if isinstance(value, str) else value
        self.ttls[key] = ttl
        return True

    def get(self, key):
        return self.values.get(self._key(key))

    def delete(self, *keys):
        removed = 0
        for key in keys:
            key = self._key(key)
            if key in self.values:
                removed += 1
                self.values.pop(key, None)
                self.ttls.pop(key, None)
        return removed

    def eval(self, script, numkeys, key, expected_instance):
        key = self._key(key)
        raw = self.values.get(key)
        if not raw:
            return 0
        payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        if payload.get("page_instance_id") != expected_instance:
            return 0
        return self.delete(key)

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

    def test_existing_article_drafts_are_isolated_by_tab_token(self):
        first = _draft_key(17, article_id=91, draft_token="tab-draft-aaaaaaaa")
        second = _draft_key(17, article_id=91, draft_token="tab-draft-bbbbbbbb")
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith(":17:article:91:tab-draft-aaaaaaaa"))
        self.assertTrue(second.endswith(":17:article:91:tab-draft-bbbbbbbb"))

    def test_legacy_existing_article_key_remains_compatible(self):
        key = _draft_key(17, article_id=91)
        self.assertTrue(key.endswith(":17:article:91"))

    def test_live_state_keeps_and_removes_individual_pages(self):
        redis = FakeRedis()
        user = SimpleNamespace(
            id=17,
            username="editor",
            user_data={"firstname": "Иван", "surname": "Редактор"},
        )
        with patch.object(config, "redis", redis):
            save_live_state(
                user,
                "page-aaaaaaaa",
                "/article/10/edit",
                resource_type="article",
                resource_id=10,
                resource_title="Статья 10",
                visibility_state="hidden",
            )
            save_live_state(
                user,
                "page-bbbbbbbb",
                "/article/20/edit",
                resource_type="article",
                resource_id=20,
                resource_title="Статья 20",
                visibility_state="visible",
            )
            items = list_live_state()
            self.assertEqual(len(items), 2)
            self.assertEqual({item["tab_id"] for item in items}, {"page-aaaaaaaa", "page-bbbbbbbb"})
            self.assertEqual({item["resource_id"] for item in items}, {10, 20})
            self.assertEqual({item["user_id"] for item in items}, {17})
            self.assertEqual({item["visibility_state"] for item in items}, {"hidden", "visible"})
            self.assertTrue(all(ttl == LIVE_TTL_SECONDS == 180 for ttl in redis.ttls.values()))

            self.assertTrue(delete_live_state(17, "page-aaaaaaaa"))
            remaining = list_live_state()

        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["tab_id"], "page-bbbbbbbb")

    def test_old_pagehide_cannot_delete_reloaded_page_presence(self):
        redis = FakeRedis()
        user = SimpleNamespace(id=17, username="editor", user_data={})
        with patch.object(config, "redis", redis):
            save_live_state(
                user,
                "same-tab-aaaaaaaa",
                "/article/10/edit",
                resource_type="article",
                resource_id=10,
                page_instance_id="old-page-aaaaaaaa",
            )
            save_live_state(
                user,
                "same-tab-aaaaaaaa",
                "/article/10/edit",
                resource_type="article",
                resource_id=10,
                page_instance_id="new-page-bbbbbbbb",
            )

            self.assertFalse(
                delete_live_state(
                    17,
                    "same-tab-aaaaaaaa",
                    page_instance_id="old-page-aaaaaaaa",
                )
            )
            current = list_live_state()
            self.assertEqual(len(current), 1)
            self.assertEqual(current[0]["page_instance_id"], "new-page-bbbbbbbb")

            self.assertTrue(
                delete_live_state(
                    17,
                    "same-tab-aaaaaaaa",
                    page_instance_id="new-page-bbbbbbbb",
                )
            )
            self.assertEqual(list_live_state(), [])


class AdminCollaborationMultitabStaticTests(unittest.TestCase):
    def test_article_draft_token_is_used_for_existing_and_new_articles(self):
        autosave = (ROOT / "static/js/article-autosave.js").read_text(encoding="utf-8")
        self.assertIn("admin:article-draft-token:${articleId}", autosave)
        self.assertIn("data.set('draft_token', draftToken)", autosave)
        self.assertIn("query.set('draft_token', draftToken)", autosave)
        self.assertIn("claimDraftToken", autosave)
        self.assertIn("article-draft-claim", autosave)

    def test_autosave_serializes_pending_write_before_manual_submit(self):
        autosave = (ROOT / "static/js/article-autosave.js").read_text(encoding="utf-8")
        self.assertIn("changeRevision === revisionAtStart", autosave)
        self.assertIn("await flushDraft()", autosave)
        self.assertIn("isSubmitting", autosave)
        self.assertIn("beforeunload", autosave)
        self.assertIn("unsavedFile", autosave)

    def test_live_presence_reuses_identity_across_navigation_and_claims_duplicates(self):
        live = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")
        self.assertIn("const presenceStorageKey = 'admin-live-presence-id'", live)
        self.assertIn("storedPresenceId() || randomId()", live)
        self.assertIn("sessionStorage.getItem(presenceStorageKey)", live)
        self.assertIn("sessionStorage.setItem(presenceStorageKey, id)", live)
        self.assertIn("new BroadcastChannel(presenceChannelName)", live)
        self.assertIn("presenceId = await claimPresenceId()", live)
        self.assertIn("const pageInstanceId = randomId()", live)
        self.assertGreaterEqual(live.count("page_instance_id: pageInstanceId"), 3)
        self.assertIn("method: 'DELETE'", live)
        self.assertIn("keepalive: true", live)
        self.assertIn("window.addEventListener('pagehide', leave)", live)
        self.assertIn("visibility_state: document.visibilityState", live)
        self.assertNotIn("navigation?.type === 'reload'", live)

    def test_live_widget_distinguishes_own_other_tabs_from_other_users(self):
        live = (ROOT / "static/js/admin-live-state.js").read_text(encoding="utf-8")
        self.assertIn("const ownTabs = sameArticle.filter", live)
        self.assertIn("const otherUsers = sameArticle.filter", live)
        self.assertIn("Эта статья также открыта у вас ещё в одной вкладке", live)
        self.assertIn("function groupByUser(items)", live)
        self.assertIn("resources.slice(0, 4)", live)


if __name__ == "__main__":
    unittest.main()
