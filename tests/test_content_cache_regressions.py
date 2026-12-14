import json
import os
from uuid import uuid4
import unittest
from unittest.mock import patch

from flask import Flask
from pydantic import ValidationError
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article, Category, ContentCacheVersion, User
from database import Base, engine as configured_engine
from setting import config
from redis import Redis
from flask_caching import Cache
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from schemas.content import ArticleSchema, CategoryTreeSchema
from services.public_content import get_public_article, get_public_category_tree
from utils.content_cache import make_content_cache_key


class MemoryRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value.encode("utf-8") if isinstance(value, str) else value
        return True

    def delete(self, key):
        return int(self.data.pop(key, None) is not None)


class ContentCacheRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.config.update(
            CACHE_TYPE="SimpleCache",
            CACHE_DEFAULT_TIMEOUT=300,
            CONTENT_CACHE_ENABLED=True,
            CONTENT_CACHE_TIMEOUT=300,
        )

    def setUp(self):
        self.redis = MemoryRedis()
        self.redis_patch = patch("utils.content_cache.redis_client", self.redis)
        self.redis_patch.start()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()
        self.category = Category(name="Храмы", slug="hramy")
        self.author = User(
            username="editor",
            email="editor@example.test",
            hash_password="unused",
            user_data={"firstname": "Иван", "role": "editor"},
        )
        self.article = Article(
            title="Первоначальный заголовок",
            content="<p>Текст</p>",
            slug="first-article",
            status="published",
            category=self.category,
            author=self.author,
        )
        self.session.add(self.article)
        self.session.commit()

    def tearDown(self):
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.redis_patch.stop()

    def _raw_cache_value(self, logical_key):
        token = self.session.execute(
            select(ContentCacheVersion.token).where(
                ContentCacheVersion.scope == "public"
            )
        ).scalar_one()
        raw = self.redis.get(make_content_cache_key(token, logical_key))
        return json.loads(raw) if raw is not None else None

    def _drop_cache_version_table(self):
        ContentCacheVersion.__table__.drop(self.engine)

    def test_article_cache_contains_json_data_and_returns_a_schema(self):
        with self.app.app_context():
            article = get_public_article(self.session, self.article.slug)
            raw = self._raw_cache_value(f"article:{self.article.slug}")

        self.assertIsInstance(article, ArticleSchema)
        self.assertIsInstance(raw, dict)
        self.assertIsInstance(raw["created_at"], str)
        self.assertIsInstance(raw["category"], dict)
        self.assertNotIsInstance(raw, Article)

    def test_cached_schema_is_detached_and_immutable(self):
        with self.app.app_context():
            article = get_public_article(self.session, self.article.slug)
        self.session.close()

        self.assertEqual(article.category.name, "Храмы")
        self.assertEqual(article.author.user_data["firstname"], "Иван")
        with self.assertRaises(ValidationError):
            article.title = "Нельзя изменить кэшированный снимок"

    def test_successful_commit_switches_cache_generation(self):
        with self.app.app_context():
            before = get_public_article(self.session, self.article.slug)
            self.article.title = "Обновлённый заголовок"
            self.session.commit()
            after = get_public_article(self.session, self.article.slug)

        self.assertEqual(before.title, "Первоначальный заголовок")
        self.assertEqual(after.title, "Обновлённый заголовок")

    def test_rollback_preserves_previous_cache_generation(self):
        with self.app.app_context():
            before = get_public_article(self.session, self.article.slug)
            self.article.title = "Несохранённый заголовок"
            pending = get_public_article(self.session, self.article.slug)
            self.session.rollback()
            after = get_public_article(self.session, self.article.slug)

        self.assertEqual(pending.title, "Несохранённый заголовок")
        self.assertEqual(after.title, before.title)

    def test_category_tree_is_a_validated_schema_without_orm_objects(self):
        child = Category(name="Соборы", slug="sobory", parent=self.category)
        self.session.add(child)
        self.session.commit()

        with self.app.app_context():
            nodes = get_public_category_tree(self.session)
            raw = self._raw_cache_value("category-tree")
            validated = CategoryTreeSchema.model_validate(raw)

        self.assertEqual(nodes[0].category.name, "Храмы")
        self.assertEqual(nodes[0].children[0].category.name, "Соборы")
        self.assertEqual(validated.nodes, nodes)

    def test_missing_cache_version_table_falls_back_to_database_reads(self):
        self._drop_cache_version_table()

        with self.app.app_context():
            article = get_public_article(self.session, self.article.slug)

        self.assertIsInstance(article, ArticleSchema)
        self.assertEqual(article.title, "Первоначальный заголовок")
        self.assertEqual(self.redis.data, {})

    def test_missing_cache_version_table_does_not_break_content_writes(self):
        self._drop_cache_version_table()
        self.article.title = "Изменение до применения миграции"

        self.session.commit()

        self.assertEqual(self.article.title, "Изменение до применения миграции")

    def test_new_tag_does_not_overwrite_article_slug(self):
        article = Article.create_with_tags_and_preview(
            self.session,
            title="Статья с новым тегом",
            content="<p>Текст</p>",
            slug="article-own-slug",
            category_id=self.category.id,
            author_id=self.author.id,
            tags_str="История, история",
            status="published",
        )

        self.assertEqual(article.slug, "article-own-slug")
        self.assertEqual([tag.name for tag in article.tags], ["История"])



@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires PostgreSQL and Redis")
class ServiceIntegrationTests(unittest.TestCase):
    """Use the migrated disposable database and the configured real Redis."""

    def setUp(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertEqual(configured_engine.dialect.name, "postgresql")
        self.redis = config.redis
        self.assertTrue(self.redis.ping())
        suffix = uuid4().hex
        self.slug = f"integration-{suffix}"
        self.prefix = f"vrn-integration:{suffix}:"
        self.Session = sessionmaker(bind=configured_engine)
        self.app = Flask(__name__)
        self.app.config.update(
            CACHE_TYPE="RedisCache",
            CACHE_REDIS_HOST=self.redis,
            CACHE_KEY_PREFIX=self.prefix,
            CONTENT_CACHE_ENABLED=True,
            CONTENT_CACHE_TIMEOUT=60,
        )
        self.addCleanup(self._delete_cache_keys)
        with self.Session() as session:
            category = Category(name="Integration", slug=self.slug)
            author = User(
                username=self.slug, email=f"{suffix}@example.test",
                hash_password="unused", user_data={"firstname": "Integration"},
            )
            article = Article(
                title="Before", content="<p>Text</p>", slug=self.slug,
                status="published", category=category, author=author,
            )
            session.add(article)
            session.flush()
            ids = (article.id, category.id, author.id)
            session.commit()
        self.addCleanup(self._delete_fixture, ids)

    def _delete_cache_keys(self):
        for key in self.redis.scan_iter(match=f"{self.prefix}*"):
            self.redis.delete(key)

    def _delete_fixture(self, ids):
        with self.Session() as session:
            for model, ident in zip((Article, Category, User), ids):
                obj = session.get(model, ident)
                if obj is not None:
                    session.delete(obj)
                    session.flush()
            session.commit()

    def _read(self):
        with self.app.app_context(), self.Session() as session:
            data = get_public_article(session, self.slug)
            token = session.execute(
                select(ContentCacheVersion.token).where(
                    ContentCacheVersion.scope == "public"
                )
            ).scalar_one()
            key = make_content_cache_key(token, f"article:{self.slug}")
            return data, token, key

    def test_migrations_and_shared_cache_commit_rollback(self):
        expected = ScriptDirectory.from_config(AlembicConfig("alembic.ini")).get_current_head()
        with configured_engine.connect() as connection:
            self.assertEqual(MigrationContext.configure(connection).get_current_revision(), expected)

        before, token, key = self._read()
        self.assertEqual(before.title, "Before")
        self.assertEqual(json.loads(self.redis.get(key))["title"], "Before")
        self.assertGreater(self.redis.ttl(key), 0)
        self.assertLessEqual(self.redis.ttl(key), 60)
        # A fresh session must return the actual Redis hit, not a second ORM load.
        with patch.object(Article, "get_published_by_slug", side_effect=AssertionError("cache miss")):
            cached, _, _ = self._read()
        self.assertEqual(cached.title, "Before")

        with self.Session() as writer:
            article = writer.query(Article).filter_by(slug=self.slug).one()
            article.title = "Rolled back"
            writer.flush()
            writer.rollback()
        after_rollback, rollback_token, _ = self._read()
        self.assertEqual(rollback_token, token)
        self.assertEqual(after_rollback.title, "Before")

        with self.Session() as writer:
            article = writer.query(Article).filter_by(slug=self.slug).one()
            article.title = "Committed"
            writer.commit()
        after_commit, commit_token, new_key = self._read()
        self.assertNotEqual(commit_token, token)
        self.assertNotEqual(new_key, key)
        self.assertEqual(after_commit.title, "Committed")
        self.assertEqual(json.loads(self.redis.get(new_key))["title"], "Committed")
        self.assertEqual(json.loads(self.redis.get(key))["title"], "Before")

    def test_real_redis_cache_and_failure_fallback(self):
        # Exercise the same Flask-Caching Redis backend as app.py.
        cache = Cache(self.app)
        with self.app.app_context():
            self.assertTrue(cache.set("probe", "shared", timeout=60))
            self.assertEqual(cache.get("probe"), "shared")
        other_app = Flask("second-integration-app")
        other_app.config.update(self.app.config)
        other_cache = Cache(other_app)
        with other_app.app_context():
            self.assertEqual(other_cache.get("probe"), "shared")

        _, _, key = self._read()
        # Redis itself rejects GET on a list (WRONGTYPE); DB fallback must work.
        self.redis.delete(key)
        self.redis.rpush(key, "not-a-cache-document")
        self.assertEqual(self._read()[0].title, "Before")

        unavailable = Redis(host="127.0.0.1", port=1,
                            socket_connect_timeout=0.2, socket_timeout=0.2)
        try:
            with patch("utils.content_cache.redis_client", unavailable):
                self.assertEqual(self._read()[0].title, "Before")
        finally:
            unavailable.close()

    def test_missing_generation_table_does_not_abort_postgresql_transaction(self):
        # DDL is transactional on PostgreSQL; rollback restores the table.
        with self.app.app_context(), self.Session() as session:
            try:
                session.execute(text("ALTER TABLE content_cache_versions RENAME TO integration_hidden_versions"))
                article = get_public_article(session, self.slug)
                self.assertEqual(article.title, "Before")
                row = session.query(Article).filter_by(slug=self.slug).one()
                row.title = "Not committed"
                session.flush()
                self.assertEqual(row.title, "Not committed")
            finally:
                session.rollback()
        self.assertEqual(self._read()[0].title, "Before")


if __name__ == "__main__":
    unittest.main()
