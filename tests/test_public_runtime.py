import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article, Category, User
from components.models.research import ArticleProfile, ArticleRelation, ArticleSource
from components.models.user import default_user_data
from database import Base
from services.public_content import (
    get_public_article,
    get_public_article_directory,
    get_public_category_page,
    get_public_category_tree,
    get_public_home,
)
from utils import search as search_utils
from views.public.search import router as search_router


class PublicContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.config.update(
            SECRET_KEY="tests",
            CONTENT_CACHE_ENABLED=False,
            CACHE_KEY_PREFIX="tests:",
        )

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()

        self.root = Category(name="История", slug="history", description="Корень")
        self.category = Category(
            name="Духовенство", slug="clergy", description="Раздел", parent=self.root
        )
        self.author = User(
            username="author",
            email="private@example.test",
            hash_password="secret-hash",
            user_data={
                **default_user_data(),
                "firstname": "Иван",
                "surname": "Петров",
                "role": "admin",
                "private_note": "не публиковать",
            },
        )
        self.session.add_all([self.root, self.category, self.author])
        self.session.flush()

        self.article = Article(
            title="Иерей Иван Петров",
            content="<p>Биография</p>",
            slug="ivan-petrov",
            status="published",
            category=self.category,
            author=self.author,
            preview_image="ivan.webp",
            commemoration_date=date.today().replace(year=1900),
            commemoration_type="clergy_death",
            created_at=datetime(2026, 1, 1),
            updated_at=datetime(2026, 2, 1),
        )
        self.related = Article(
            title="Покровский храм",
            content="<p>Храм</p>",
            slug="pokrov-temple",
            status="published",
            category=self.category,
            author=self.author,
            created_at=datetime(2026, 1, 2),
        )
        self.draft_related = Article(
            title="Черновик",
            content="draft",
            slug="draft-related",
            status="draft",
            category=self.category,
            author=self.author,
            created_at=datetime(2026, 1, 3),
        )
        self.session.add_all([self.article, self.related, self.draft_related])
        self.session.flush()
        self.article.profile = ArticleProfile(kind="person", secular_name="Иван Петров")
        self.article.sources.append(ArticleSource(title="ГАВО", archive_code="Ф. 1", position=0))
        self.article.outgoing_relations.extend(
            [
                ArticleRelation(
                    related_article=self.related,
                    relation_type="served_at",
                    note="служил",
                ),
                ArticleRelation(
                    related_article=self.draft_related,
                    relation_type="mentioned_with",
                ),
            ]
        )
        self.session.commit()

    def tearDown(self):
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_article_schema_is_detached_public_and_filters_unpublished_relations(self):
        with self.app.app_context():
            result = get_public_article(self.session, self.article.slug)

        self.assertEqual(result.title, "Иерей Иван Петров")
        self.assertEqual(result.category.parent.slug, "history")
        self.assertEqual(result.author.user_data["firstname"], "Иван")
        self.assertNotIn("role", result.author.user_data)
        self.assertNotIn("private_note", result.author.user_data)
        self.assertEqual(result.profile.kind, "person")
        self.assertEqual(result.sources[0].archive_code, "Ф. 1")
        self.assertEqual([item.slug for item in result.related_articles], ["pokrov-temple"])
        self.assertIsNone(get_public_article(self.session, "missing"))
        self.assertIsNone(get_public_article(self.session, self.draft_related.slug))

    def test_category_tree_page_and_directory_expose_only_public_content(self):
        with self.app.app_context():
            tree = get_public_category_tree(self.session)
            page = get_public_category_page(self.session, "clergy", page=0, per_page=999)
            directory = get_public_article_directory(self.session)

        self.assertEqual(tree[0].category.slug, "history")
        self.assertEqual(tree[0].children[0].category.slug, "clergy")
        self.assertEqual(page.category.slug, "clergy")
        self.assertEqual(page.category.parent.slug, "history")
        self.assertEqual(
            {article.slug for article in page.articles},
            {"ivan-petrov", "pokrov-temple"},
        )
        self.assertNotIn("draft-related", {item.slug for item in directory.items})
        self.assertIsNone(get_public_category_page(self.session, "missing", page=1))

    def test_home_has_latest_articles_count_and_today_commemoration(self):
        for index in range(3):
            self.session.add(
                Article(
                    title=f"Поздняя {index}",
                    content="text",
                    slug=f"late-{index}",
                    status="published",
                    category=self.category,
                    author=self.author,
                    created_at=datetime(2026, 3, index + 1),
                )
            )
        self.session.commit()

        with self.app.app_context():
            home = get_public_home(self.session)

        self.assertEqual(home.articles_count, 5)
        self.assertEqual(len(home.latest_articles), 3)
        self.assertEqual(home.latest_articles[0].slug, "late-2")
        self.assertIn("ivan-petrov", [item.slug for item in home.today_commemorations])


class SearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.index_dir = os.path.join(self.temp_dir.name, "index")
        self.index_patch = patch.object(search_utils, "INDEX_DIR", self.index_dir)
        self.index_patch.start()

        category = Category(name="Храмы", slug="hramy")
        author = User(
            username="author",
            email="author@example.test",
            hash_password="unused",
            user_data={**default_user_data(), "firstname": "Иван", "surname": "Петров"},
        )
        self.published = Article(
            title="Покровский храм Воронежа",
            content="<p>История старинного храма</p>",
            slug="pokrov",
            status="published",
            category=category,
            author=author,
        )
        self.draft = Article(
            title="Секретный храм",
            content="не опубликовано",
            slug="secret",
            status="draft",
            category=category,
            author=author,
        )
        self.session.add_all([self.published, self.draft])
        self.session.commit()

    def tearDown(self):
        self.index_patch.stop()
        self.temp_dir.cleanup()
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_normalization_strips_html_and_handles_inflection(self):
        self.assertEqual(search_utils.normalize_text("<b>Храмами</b>"), "храм")
        self.assertEqual(search_utils.normalize_query(""), "")

    def test_rebuild_search_add_and_delete_index(self):
        count = search_utils.rebuild_index(self.session, Article)
        self.assertEqual(count, 1)

        results = search_utils.search_articles("Покровский")
        self.assertEqual([item["slug"] for item in results], ["pokrov"])
        self.assertEqual(results[0]["category_slug"], "hramy")
        self.assertEqual(results[0]["author"], "Петров Иван")
        self.assertEqual(search_utils.search_articles("Секретный"), [])

        search_utils.delete_article_from_index(self.published.id)
        self.assertEqual(search_utils.search_articles("Покровский"), [])
        search_utils.add_article_to_index(self.published)
        self.assertEqual(search_utils.search_articles("Покровский")[0]["slug"], "pokrov")

    def test_ensure_index_rebuilds_when_database_count_changes(self):
        search_utils.get_index()
        search_utils.ensure_index(self.session, Article)
        self.assertEqual(search_utils.search_articles("Покровский")[0]["slug"], "pokrov")

    def test_equal_count_drift_and_stale_content_are_repaired_in_background(self):
        search_utils.rebuild_index(self.session, Article)
        self.published.status = "draft"
        self.draft.status = "published"
        self.session.commit()
        with patch.object(search_utils, "rebuild_index") as rebuild, patch.object(search_utils, "ensure_index") as ensure:
            self.assertEqual(search_utils.search_articles("Покровский", db_session=self.session, Article=Article), [])
            rebuild.assert_not_called()
            ensure.assert_not_called()
        # Index still contains one document for the wrong ID.
        search_utils.ensure_index(self.session, Article)
        self.assertEqual(search_utils.search_articles("Секретный", db_session=self.session, Article=Article)[0]["slug"], "secret")
        self.draft.title = "Изменённое название"
        self.session.commit()
        self.assertEqual(search_utils.search_articles("Секретный", db_session=self.session, Article=Article), [])
        search_utils.ensure_index(self.session, Article)
        self.assertEqual(search_utils.search_articles("Изменённое", db_session=self.session, Article=Article)[0]["slug"], "secret")

    def test_single_article_sync_filters_drafts_and_deleted(self):
        search_utils.add_article_to_index(self.draft)
        self.assertEqual(search_utils.search_articles("Секретный"), [])
        self.draft.status = "published"
        self.session.commit()
        search_utils.add_article_to_index(self.draft)
        self.assertEqual(search_utils.search_articles("Секретный")[0]["slug"], "secret")
        self.draft.status = "deleted"
        self.session.commit()
        search_utils.add_article_to_index(self.draft)
        self.assertEqual(search_utils.search_articles("Секретный"), [])

    def test_background_repair_upgrades_legacy_schema_without_read_side_rebuild(self):
        from whoosh.fields import Schema
        from whoosh.index import create_in
        os.makedirs(self.index_dir)
        legacy = Schema(**{name: search_utils.schema[name] for name in search_utils.schema.names()
                           if name != "fingerprint"})
        idx = create_in(self.index_dir, legacy)
        writer = idx.writer()
        writer.add_document(id=str(self.published.id), title=self.published.title,
                            slug=self.published.slug)
        writer.commit()
        self.assertNotIn("fingerprint", search_utils.get_index().schema.names())
        self.assertEqual(search_utils.search_articles("Покровский", db_session=self.session, Article=Article), [])
        search_utils.ensure_index(self.session, Article)
        self.assertEqual(search_utils.search_articles("Покровский", db_session=self.session, Article=Article)[0]["slug"], "pokrov")

    def test_celery_reconciliation_uses_existing_session_and_index(self):
        from celery_app import celery_app, reconcile_search_index
        with patch("database.SessionFactory", return_value=self.Session()):
            self.assertEqual(reconcile_search_index.run(), 1)
        self.assertEqual(celery_app.conf.beat_schedule["reconcile-search-index-every-10-minutes"]["task"],
                         "search.reconcile_index")
        self.assertEqual(search_utils.search_articles("Покровский")[0]["slug"], "pokrov")


class SearchAjaxViewTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "tests"
        self.app.add_url_rule(
            "/<category_slug>/<article_slug>",
            endpoint="public.article_detail_with_category",
            view_func=lambda category_slug, article_slug: "article",
        )
        self.app.add_url_rule(
            "/article/<article_slug>",
            endpoint="public.article_detail",
            view_func=lambda article_slug: "article",
        )
        search_router.install(self.app)
        self.client = self.app.test_client()

    def test_short_query_returns_empty_without_searching(self):
        fake_session = MagicMock()
        with patch("components.decorators.db.db_session", fake_session), patch(
            "views.public.search.views.search_articles"
        ) as search:
            response = self.client.get("/search/suggest?q=я")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [])
        search.assert_not_called()
        fake_session.close.assert_called_once()

    def test_results_build_category_and_fallback_urls(self):
        rows = [
            {
                "title": "Храм",
                "slug": "temple",
                "category_slug": "churches",
                "category": "Храмы",
                "author": "Иван",
            },
            {
                "title": "Без раздела",
                "slug": "orphan",
                "category_slug": "",
                "category": "",
                "author": "",
            },
        ]
        with patch("components.decorators.db.db_session", MagicMock()), patch(
            "views.public.search.views.search_articles", return_value=rows
        ) as search:
            response = self.client.get("/search/suggest?q=храм")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload[0]["url"], "/churches/temple")
        self.assertEqual(payload[1]["url"], "/article/orphan")
        search.assert_called_once()


if __name__ == "__main__":
    unittest.main()

