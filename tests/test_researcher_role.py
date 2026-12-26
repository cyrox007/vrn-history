"""Private researcher role: real login, own materials and editorial boundaries."""
import unittest
from uuid import uuid4

from bs4 import BeautifulSoup
from sqlalchemy import select
from components.models import (Article, ArticleCitation, ResearchSource, ResearchCollection,
                               ResearchWorkspaceItem, ResearchSuggestion, User, UserActivity)
from services.historical_access import article_manageable, article_visible
from services.research_review import article_actor, question_stats, resolve_question
from services.research_workspace import review_correction
from services.historical_editor import editor_state
from services.dictionary import article_links
import test_admin_runtime_routes as fixtures


class ResearcherRoleTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.AdminRuntimeRouteTests()
        self.fx.setUpClass()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.db = self.fx.db
        self.staff = self.fx.client
        self.app = self.fx.app
        self.url = self.fx._url
        self.workspace = self.url("researcher.workspace")
        user = User.create_user(self.db, "workspace-account", "research@example.com",
                                "researcher-password", role="researcher")
        other = User.create_user(self.db, "workspace-other", "other@example.com",
                                 "researcher-password", role="researcher")
        article = self.db.get(Article, self.fx.article_id)
        # Demoted editor retaining authorship must not acquire editing authority.
        article.author_id = user.id
        private = Article(title="Закрытая собственная статья", slug="private-research",
                          status="draft", content="<p>Закрытый текст</p>", author_id=user.id)
        source = ResearchSource(title="Открытый источник", source_type="archive", fingerprint=uuid4().hex)
        hidden = ResearchSource(title="Закрытый источник", source_type="archive", fingerprint=uuid4().hex)
        self.db.add_all([private, hidden, ArticleCitation(article=article, source=source, pages="1")])
        self.db.flush()
        self.uid, self.other, self.private, self.sid = user.id, other.id, private.id, source.id
        self.db.commit()
        self.client, response = self.login("workspace-account")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, self.workspace)

    def login(self, username, password="researcher-password", next_path=None):
        client = self.app.test_client()
        response = client.post(self.url("auth.login"), query_string={"next": next_path} if next_path else {},
                               data={"username_or_email": username, "password": password})
        return client, response

    def test_role_login_navigation_and_every_admin_route(self):
        user = self.fx._fresh(User, self.uid)
        self.assertTrue(user.has_access)
        self.assertFalse(user.can_access_admin)
        self.assertFalse(user.is_admin)
        response = self.client.get(self.workspace)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store, max-age=0", response.headers["Cache-Control"])
        html = BeautifulSoup(response.data, "html.parser")
        self.assertIn("Исследователь", html.get_text())
        self.assertNotIn("Админ-панель", html.get_text())
        self.assertIsNone(html.select_one('meta[name="admin-live-state-url"]'))
        self.assertIsNone(html.select_one('meta[name="research-suggestions-url"]'))
        cms = self.url("admin.dashboard")
        self.assertFalse(any(a.get("href", "").startswith(cms) and
                             a.get("href") != self.url("auth.change_password")
                             for a in html.select("a[href]")))
        self.assertEqual(self.workspace, self.login("workspace-account", next_path=cms)[1].location)
        next_path = self.workspace + "?target_kind=article&target_id=" + str(self.fx.article_id)
        self.assertEqual(next_path, self.login("workspace-account", next_path=next_path)[1].location)
        # Local disposable application: no actual server data or remote requests.
        with self.app.test_request_context("/"):
            rules = [rule for rule in self.app.url_map.iter_rules() if rule.endpoint.startswith("admin.")]
            requests = [(rule.endpoint, rule.build(
                {arg: rule.defaults[arg] if rule.defaults and arg in rule.defaults else self.fx.article_id
                 for arg in rule.arguments})[1], method)
                for rule in rules for method in sorted(rule.methods - {"OPTIONS"})]
        self.assertGreaterEqual(len(requests), 60)
        before = self.db.query(UserActivity).count()
        for endpoint, path, method in requests:
            with self.subTest(endpoint=endpoint, method=method):
                self.assertEqual(403, self.client.open(path, method=method).status_code)
        self.assertEqual(before, self.db.query(UserActivity).count())
        self.assertEqual(self.uid, self.fx._fresh(Article, self.fx.article_id).author_id)
        self.assertEqual("published", self.fx._fresh(Article, self.fx.article_id).status)

    def test_private_material_and_review_without_publication(self):
        endpoint = self.workspace
        submit = dict(action="submit_correction", article_id=self.fx.article_id, source_id=self.sid,
                      locator="1", quote="Цитата", fragment="Текст", proposed_text="Уточнение")
        self.assertEqual(200, self.client.post(endpoint, json={"action": "create_collection",
                                                             "name": "Личные материалы"}).status_code)
        collection = self.db.query(ResearchCollection).one()
        self.assertEqual(200, self.client.post(endpoint, json={"action": "create_item", "kind": "note",
            "title": "Личная запись", "text": "PRIVATE", "collection_id": collection.id}).status_code)
        item_id = self.db.query(ResearchWorkspaceItem).one().id
        self.assertEqual(200, self.client.post(endpoint, json=submit).status_code)
        correction = self.db.query(ResearchSuggestion).one()
        correction_id = correction.id
        self.assertEqual(("pending", self.uid), (correction.status, correction.submitted_by))
        self.assertIn(b"PRIVATE", self.client.get(endpoint).data)
        other, _ = self.login("workspace-other")
        self.assertNotIn(b"PRIVATE", other.get(endpoint).data)
        self.assertNotIn("Предложение №".encode(), other.get(endpoint).data)
        self.assertEqual(404, other.post(endpoint, json={"action": "delete_item", "id": item_id,
                                                         "version": 1}).status_code)
        self.assertNotIn(b"PRIVATE", self.staff.get(endpoint).data)
        self.assertEqual([], self.client.get(endpoint, query_string={"find_source":"Закрытый"}).json["items"])
        self.assertEqual(404, self.client.get(endpoint, query_string={"target_kind": "article",
                                                                    "target_id": self.private}).status_code)
        self.assertEqual(404, self.client.post(endpoint, json={**submit, "article_id": self.private}).status_code)
        article = self.fx._fresh(Article, self.fx.article_id)
        before = article.content
        actor = self.fx._fresh(User, self.uid)
        with self.assertRaises(PermissionError):
            review_correction(self.db, article, actor, correction, "accept")
        with self.assertRaises(PermissionError):
            resolve_question(self.db,self.uid,correction_id,expected_version=1,action="accept",reason="Нет полномочий")
        decision = dict(action="accept", expected_version=1, reason="Сверено")
        review = self.url("admin.article_research_suggestion_review", suggestion_id=correction_id)
        self.assertEqual(403, self.client.post(review, json=decision).status_code)
        self.assertEqual(200, self.staff.post(review, json=decision).status_code)
        self.assertEqual("accepted", self.fx._fresh(ResearchSuggestion, correction_id).status)
        self.assertEqual(before, self.fx._fresh(Article, self.fx.article_id).content)
        self.assertIn("принято к редакционной работе".encode(), self.client.get(endpoint).data)

    def test_services_deny_even_own_articles_and_role_lifecycle(self):
        actor = self.fx._fresh(User, self.uid)
        for predicate in (article_manageable(actor), article_visible(actor)):
            self.assertEqual([], list(self.db.scalars(select(Article.id).where(predicate))))
        for action in (lambda: article_actor(self.db, actor.id, self.db.get(Article, self.fx.article_id)),
                       lambda: question_stats(self.db, actor.id),
                       lambda: editor_state(self.db, actor.id, self.fx.article_id),
                       lambda: article_links(self.db, actor, self.fx.article_id)):
            with self.assertRaises(PermissionError):
                action()
        # Existing administrator can list and explicitly assign the new role.
        self.assertIn("Исследователь".encode(), self.staff.get(
            self.url("admin.users_list"), query_string={"role": "researcher"}).data)
        account_path = self.url("admin.user_account", user_id=self.uid)
        self.assertEqual(403, self.client.post(account_path, data={
            "account-username": actor.username, "account-email": actor.email, "account-role": "admin"}).status_code)
        self.assertEqual("researcher", self.fx._fresh(User,self.uid).role)
        self.assertEqual(302, self.staff.post(account_path, data={
            "account-username": actor.username, "account-email": actor.email, "account-role": "editor"}).status_code)
        self.assertEqual("editor", self.fx._fresh(User,self.uid).role)
        self.assertEqual(1, self.fx._fresh(User,self.uid).session_version)
        self.assertIn(self.url("auth.login"), self.client.get(self.workspace).location)
        upgraded, login = self.login("workspace-account")
        self.assertEqual(self.url("admin.dashboard"), login.location)
        self.assertEqual(200, upgraded.get(self.url("admin.dashboard")).status_code)
        self.assertEqual(302, self.staff.post(account_path, data={
            "account-username": actor.username, "account-email": actor.email, "account-role": "researcher"}).status_code)
        self.assertIn(self.url("auth.login"), upgraded.get(self.url("admin.dashboard")).location)
        fresh, _ = self.login("workspace-account")
        self.assertEqual(403, fresh.get(self.url("admin.dashboard")).status_code)
        self.assertEqual(302, self.staff.post(self.url("admin.user_block",user_id=self.uid)).status_code)
        self.assertIn(self.url("auth.login"), fresh.get(self.workspace).location)
        self.assertEqual(401, self.login("workspace-account")[1].status_code)

    def test_temporary_password_and_logout_preserve_private_boundary(self):
        reset = self.url("admin.user_change_password", user_id=self.uid)
        self.assertEqual(302, self.staff.post(reset, data={"password":"temporary-password",
                                                          "confirm_password":"temporary-password"}).status_code)
        self.assertIn(self.url("auth.login"), self.client.get(self.workspace).location)
        client, login = self.login("workspace-account", "temporary-password")
        change = self.url("auth.change_password")
        self.assertEqual(change, login.location)
        self.assertEqual(change, client.get(self.workspace).location)
        response = client.post(change, data={"current_password": "temporary-password",
                                    "password": "researcher-new-password", "confirm_password": "researcher-new-password"})
        self.assertEqual(self.workspace, response.location)
        self.assertEqual(200, client.get(self.workspace).status_code)
        self.assertEqual(403, client.get(self.url("admin.dashboard")).status_code)
        self.assertEqual(302, client.post(self.url("auth.logout")).status_code)
        self.assertIn(self.url("auth.login"), client.get(self.workspace).location)
