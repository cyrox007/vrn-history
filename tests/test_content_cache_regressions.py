import json
import unittest
from unittest.mock import patch

from flask import Flask
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from components.models import Article, Category, ContentCacheVersion, User
from database import Base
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


if __name__ == "__main__":
    unittest.main()
