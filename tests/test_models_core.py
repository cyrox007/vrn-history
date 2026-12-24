import unittest
from datetime import date, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article, Category, User
from components.models.research import ArticleProfile, ArticleRelation, ArticleSource
from components.models.tags import Tag
from components.models.user import default_user_data
from database import Base


class ModelTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()

    def tearDown(self):
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def make_user(self, username="editor", email="editor@example.test", role="editor"):
        user = User(
            username=username,
            email=email,
            hash_password="unused",
            role=role, user_data=default_user_data(),
        )
        self.session.add(user)
        self.session.flush()
        return user


class UserModelTests(ModelTestCase):
    def test_default_and_legacy_roles_are_fail_closed(self):
        self.assertNotIn("role", default_user_data())
        legacy = User(
            username="legacy",
            email="legacy@example.test",
            hash_password="unused",
            user_data={"firstname": "Старый"},
        )
        self.assertIsNone(legacy.role)
        self.assertFalse(legacy.is_admin)
        self.session.add(legacy)
        self.session.flush()
        self.assertIsNone(self.session.get(User, legacy.id).role)
        for data in (None, {}, {"role": None}, {"role": "admin"}, {"role": "editor"}, {"role": "Admin"}, {"role": "guest"}, {"role": []}, {"role": {}}, {"role": False}, {"role": 0}, [], "admin"):
            with self.subTest(data=data):
                legacy.user_data = data
                self.assertIsNone(legacy.role)
                self.assertFalse(legacy.is_admin)

    def test_editing_unassigned_profile_does_not_assign_a_role(self):
        user = self.make_user()
        user.role = None
        user.user_data = {"firstname": "Старый"}
        self.session.commit()
        user.update_profile(self.session, "Новый", None, "Автор", None, False)
        self.assertNotIn("role", user.user_data)
        self.assertIsNone(user.role)

    def test_password_create_lookup_and_duplicate_protection(self):
        user = User.create_user(self.session, "alex", "alex@example.test", "secret-123")
        self.session.commit()

        self.assertTrue(user.check_password("secret-123"))
        self.assertFalse(user.check_password("wrong"))
        self.assertEqual(user.role, "editor")
        self.assertEqual(User.get_by_username_or_email(self.session, "alex").id, user.id)
        self.assertEqual(User.get_by_username_or_email(self.session, "alex@example.test").id, user.id)

        with self.assertRaises(ValueError):
            User.create_user(self.session, "alex", "other@example.test", "secret-123")
        with self.assertRaises(ValueError):
            User.create_user(self.session, "other", "alex@example.test", "secret-123")

    def test_account_identity_cross_field_and_role_management(self):
        admin = User.create_user(self.session, "admin-u02", "admin-u02@example.test", "abcde123", role="admin")
        editor = User.create_user(self.session, "editor-u02", "editor-u02@example.test", "secret123")
        self.session.commit()
        self.assertEqual(admin.role, "admin")
        original_hash = editor.hash_password
        original_metadata = editor.user_data.copy()
        with self.assertRaises(PermissionError):
            User.update_account(self.session, editor.id, admin.id, "x-admin", "x@example.test", "editor")
        with self.assertRaises(ValueError):
            User.update_account(self.session, admin.id, admin.id, admin.username, admin.email, "editor")
        with self.assertRaises(ValueError):
            User.create_user(self.session, "another", admin.email, "secret123")
        with self.assertRaises(ValueError):
            User.create_user(self.session, editor.email, "other@example.test", "secret123")
        with self.assertRaises(ValueError):
            User.create_user(self.session, "unknown-role", "unknown@example.test", "secret123", role="guest")
        user = User.update_account(self.session, admin.id, editor.id, "updated-u02", "updated@example.test", "admin")
        self.session.commit()
        self.assertEqual(user.hash_password, original_hash)
        self.assertEqual(user.user_data, original_metadata)
        self.assertEqual(user.role, "admin")
        self.assertEqual(User.get_by_username_or_email(self.session, "updated@example.test").id, editor.id)
        self.assertIsNone(User.get_by_username_or_email(self.session, "editor-u02"))

    def test_legacy_ambiguous_identifier_fails_closed(self):
        a = self.make_user(username="legacy@example.test", email="first@example.test")
        b = self.make_user(username="second", email="legacy@example.test")
        self.session.commit()
        self.assertIsNone(User.get_by_username_or_email(self.session, "legacy@example.test"))
        self.assertEqual(User.get_by_username_or_email(self.session, "first@example.test").id, a.id)
        self.assertEqual(User.get_by_username_or_email(self.session, "second").id, b.id)

    def test_user_search_and_role_filter_preserve_pagination(self):
        admin = self.make_user(username="admin-u02", email="a@example.test", role="admin")
        editor = self.make_user(username="editor-u02", email="e@example.test", role="editor")
        unknown = self.make_user(username="old-u02", email="u@example.test")
        unknown.role = None
        unknown.user_data = {"firstname": "Редактор Икс", "role": "admin"}
        editor.user_data = {"firstname": "Редактор Икс", "role": "admin"}
        self.session.commit()
        users, pages = User.get_users(self.session, per_page=1, query="Редактор Икс")
        self.assertEqual((len(users), pages), (1, 2))
        users, pages = User.get_users(self.session, query="u02", role="admin")
        self.assertEqual([u.id for u in users], [admin.id])
        users, pages = User.get_users(self.session, query="Редактор Икс", role="unassigned")
        self.assertEqual([u.id for u in users], [unknown.id])
        self.assertEqual(User.get_users(self.session, query="%")[0], [])

    def test_user_pagination_clamps_limits_and_sorts(self):
        for index, username in enumerate(("charlie", "alice", "bob"), start=1):
            self.make_user(username, f"u{index}@example.test")
        self.session.commit()

        users, pages = User.get_users(
            self.session, page=1, per_page=2, sort="username", order="asc"
        )
        self.assertEqual([user.username for user in users], ["alice", "bob"])
        self.assertEqual(pages, 2)

        users, pages = User.get_users(
            self.session, page=-5, per_page=500, sort="username", order="desc"
        )
        self.assertEqual([user.username for user in users], ["charlie", "bob", "alice"])
        self.assertEqual(pages, 1)


class CategoryModelTests(ModelTestCase):
    def test_crud_tree_ancestors_and_descendants(self):
        root = Category.insert_category(self.session, name="Епархии", slug="eparhii")
        child = Category.insert_category(
            self.session, name="Воронежская", slug="voronezh", parent_id=root.id
        )
        leaf = Category.insert_category(
            self.session, name="Храмы", slug="hramy", parent_id=child.id
        )

        self.assertIsNotNone(root)
        self.assertEqual([item.id for item in leaf.get_ancestors()], [root.id, child.id])
        self.assertEqual(
            [item.id for item in leaf.get_ancestors(include_self=True)],
            [root.id, child.id, leaf.id],
        )
        self.assertEqual(root.get_descendants_ids(), [root.id, child.id, leaf.id])

        tree = Category.get_all_with_tree(self.session)
        self.assertEqual(tree[0]["category"].id, root.id)
        self.assertEqual(tree[0]["children"][0]["category"].id, child.id)
        self.assertEqual(
            Category.get_subcategories(self.session, child.id)[0].id,
            leaf.id,
        )

    def test_insert_rejects_missing_parent_and_delete_rejects_children(self):
        self.assertIsNone(
            Category.insert_category(
                self.session, name="Сирота", slug="orphan", parent_id=99999
            )
        )
        root = Category.insert_category(self.session, name="Корень", slug="root")
        child = Category.insert_category(
            self.session, name="Дочерняя", slug="child", parent_id=root.id
        )
        self.assertFalse(Category.delete_category(self.session, root.id))
        self.assertTrue(Category.delete_category(self.session, child.id))

    def test_update_and_unique_slug_failure_leave_session_usable(self):
        first = Category.insert_category(self.session, name="Первая", slug="same")
        duplicate = Category.insert_category(self.session, name="Вторая", slug="same")
        self.assertIsNone(duplicate)

        updated = Category.update_category(self.session, first.id, name="Обновлённая")
        self.assertEqual(updated.name, "Обновлённая")
        self.assertEqual(Category.get_by_slug(self.session, "same").id, first.id)

    def test_build_tree_ignores_cycles_and_unreachable_nodes(self):
        root = SimpleNamespace(id=1, parent_id=None)
        child = SimpleNamespace(id=2, parent_id=1)
        cycle_a = SimpleNamespace(id=3, parent_id=4)
        cycle_b = SimpleNamespace(id=4, parent_id=3)
        tree = Category.build_tree([root, child, cycle_a, cycle_b])
        self.assertEqual([node["category"].id for node in tree], [1])
        self.assertEqual(tree[0]["children"][0]["category"].id, 2)


class TagModelTests(ModelTestCase):
    def test_resolve_many_deduplicates_case_and_reuses_existing(self):
        existing = Tag(name="История", slug="istoriya")
        self.session.add(existing)
        self.session.commit()

        tags = Tag.resolve_many(self.session, "История, история, Новый тег")
        self.assertEqual([tag.name for tag in tags], ["История", "Новый тег"])
        self.assertIs(tags[0], existing)
        self.assertEqual(tags[1].slug, "novyy-teg")

    def test_slug_collisions_are_resolved_and_length_is_validated(self):
        tags = Tag.resolve_many(self.session, "Тест!, Тест?")
        self.assertEqual([tag.slug for tag in tags], ["test", "test-1"])

        with self.assertRaises(ValueError):
            Tag.resolve_many(self.session, "я" * 51)


class ArticleModelTests(ModelTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.make_user()
        self.category = Category(name="Храмы", slug="hramy")
        self.session.add(self.category)
        self.session.flush()

    def make_article(self, title, slug, status="published", **kwargs):
        article = Article(
            title=title,
            content=kwargs.pop("content", "<p>Содержательный текст</p>"),
            slug=slug,
            status=status,
            author=self.user,
            category=kwargs.pop("category", self.category),
            created_at=kwargs.pop("created_at", datetime.utcnow()),
            **kwargs,
        )
        self.session.add(article)
        self.session.flush()
        return article

    def test_article_listing_filters_sorts_and_paginates(self):
        self.make_article("Бета", "beta")
        self.make_article("Альфа", "alpha")
        self.make_article("Черновик", "draft", status="draft")
        self.session.commit()

        articles, pages = Article.get_articles(
            self.session,
            page=0,
            per_page=1,
            sort="title",
            order="asc",
            status_filter="published",
        )
        self.assertEqual([article.title for article in articles], ["Альфа"])
        self.assertEqual(pages, 2)

        articles, _ = Article.get_articles(
            self.session, status_filter=["draft"], sort="title"
        )
        self.assertEqual([article.slug for article in articles], ["draft"])

    def test_creation_resolves_tags_and_published_lookup_ignores_old_category_path(self):
        self.session.commit()
        article = Article.create_with_tags_and_preview(
            self.session,
            title="Новая статья",
            content="<p>Текст</p>",
            slug="new-article",
            category_id=self.category.id,
            author_id=self.user.id,
            tags_str="История, История",
            status="published",
        )
        self.assertEqual([tag.name for tag in article.tags], ["История"])
        loaded = Article.get_published_by_slug(self.session, "new-article")
        self.assertEqual(loaded.id, article.id)
        self.assertEqual(Article.articles_count(self.session, status="published"), 1)
        self.assertIsNone(Article.get_published_by_slug(self.session, "missing"))

    def test_quality_stats_and_problem_groups_match_article_state(self):
        self.make_article("Пустая", "empty", content="")
        self.make_article("Без картинки", "no-preview", preview_image=None)
        self.make_article("Черновик", "draft", status="draft")
        self.make_article("Без категории", "orphan", category=None)
        self.session.commit()

        stats = Article.content_quality_stats(self.session)
        self.assertEqual(stats["published"], 3)
        self.assertEqual(stats["draft"], 1)
        self.assertGreaterEqual(stats["empty"], 1)
        self.assertGreaterEqual(stats["no_preview"], 3)
        self.assertEqual(stats["no_category"], 1)

        problems = Article.get_problematic_articles(self.session)
        self.assertIn("empty", [article.slug for article in problems["empty_content"]])
        self.assertIn("orphan", [article.slug for article in problems["no_category"]])
        self.assertEqual([article.slug for article in problems["draft"]], ["draft"])

    def test_today_commemorations_only_returns_published_matching_day(self):
        target = date(2026, 9, 13)
        self.make_article(
            "Память сегодня",
            "today",
            commemoration_date=date(1901, 9, 13),
            commemoration_type="clergy_death",
        )
        self.make_article(
            "Другой день", "other", commemoration_date=date(1901, 9, 14)
        )
        self.make_article(
            "Черновик сегодня",
            "draft-today",
            status="draft",
            commemoration_date=date(1901, 9, 13),
        )
        self.session.commit()

        result = Article.get_today_commemorations(self.session, today=target)
        self.assertEqual([article.slug for article in result], ["today"])


class ResearchModelTests(ModelTestCase):
    def test_profile_sources_and_relation_constraints_are_persisted(self):
        user = self.make_user()
        category = Category(name="Люди", slug="people")
        self.session.add(category)
        first = Article(
            title="Иван", content="text", slug="ivan", status="published",
            author=user, category=category,
        )
        second = Article(
            title="Храм", content="text", slug="temple", status="published",
            author=user, category=category,
        )
        self.session.add_all([first, second])
        self.session.flush()

        first.profile = ArticleProfile(kind="person", secular_name="Иван Петров")
        first.sources.append(ArticleSource(title="Архив", position=0))
        relation = ArticleRelation(
            article=first,
            related_article=second,
            relation_type="served_at",
        )
        self.session.add(relation)
        self.session.commit()

        self.assertEqual(first.profile.kind, "person")
        self.assertEqual(first.sources[0].title, "Архив")
        self.assertEqual(first.outgoing_relations[0].related_article.slug, "temple")

        self.session.add(
            ArticleRelation(
                article_id=first.id,
                related_article_id=second.id,
                relation_type="served_at",
            )
        )
        with self.assertRaises(IntegrityError):
            self.session.commit()
        self.session.rollback()


if __name__ == "__main__":
    unittest.main()
