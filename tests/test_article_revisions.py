import unittest
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch, MagicMock
from setting import config

from flask import url_for
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import (
    Article, ArticleProfile, ArticleRelation, ArticleRevision, ArticleSource,
    Category, Tag, User,
)
from components.models.user import default_user_data
from database import Base
from services.article_revisions import (
    diff_snapshots, record_revision, restore_snapshot, snapshot_article,
)


ROOT = Path(__file__).resolve().parents[1]


class ArticleRevisionRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()

        self.admin = User(
            username="revision-admin",
            email="revision-admin@example.test",
            hash_password="unused",
            user_data={
                **default_user_data(),
                "firstname": "Редактор",
                "surname": "Версий",
                "role": "admin",
            },
        )
        self.admin.set_password("password")
        self.category = Category(name="История", slug="history")
        self.other_category = Category(name="Другая", slug="other")
        self.related = Article(
            title="Связанная статья",
            content="<p>Связанный текст</p>",
            slug="related-revision",
            status="published",
            author=self.admin,
            category=self.category,
        )
        self.article = Article(
            title="Первая версия",
            content="<p>Старый текст</p>",
            slug="revision-article",
            status="published",
            author=self.admin,
            category=self.category,
            created_at=datetime(2026, 9, 1, 10, 0, 0),
            updated_at=datetime(2026, 9, 1, 10, 0, 0),
            commemoration_date=date(1937, 10, 22),
            commemoration_type="clergy_death",
        )
        self.article.tags = [Tag(name="История", slug="istoriya")]
        self.article.profile = ArticleProfile(
            kind="person",
            alternate_names="Иван Иванов",
            birth_date=date(1880, 1, 2),
            death_date=date(1937, 10, 22),
            church_rank="священник",
        )
        self.article.sources = [
            ArticleSource(
                title="Архив",
                publication="ВЕВ",
                publication_year=1901,
                issue="4",
                pages="10-12",
                archive_code="Ф.1 Оп.2",
                url="https://example.test/source",
                note="Первичный источник",
                position=0,
            )
        ]
        self.article.outgoing_relations = [
            ArticleRelation(
                related_article=self.related,
                relation_type="mentioned_with",
                note="В одном документе",
            )
        ]
        self.db.add_all([self.admin, self.category, self.other_category, self.related, self.article])
        self.db.commit()
        self.admin_id = self.admin.id
        self.article_id = self.article.id
        self.category_id = self.category.id
        self.related_id = self.related.id

        self.stack = ExitStack()
        self.stack.enter_context(patch("components.decorators.db.db_session", self.db))
        self.stack.enter_context(patch("components.decorators.auth.db_session", self.db))
        self.stack.enter_context(patch("views.dashboard.articles.revisions.SessionFactory", side_effect=self.Session))
        self.stack.enter_context(patch("services.admin_audit.SessionFactory", side_effect=self.Session))
        self.stack.enter_context(patch("views.dashboard.articles.views.add_article_to_index"))
        self.stack.enter_context(patch("views.dashboard.articles.views.delete_article_from_index"))
        self.stack.enter_context(patch("views.dashboard.articles.revisions.add_article_to_index"))

        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["user_id"] = self.admin_id
            sess["username"] = self.admin.username

    def tearDown(self):
        self.stack.close()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _url(self, endpoint, **values):
        with self.app.test_request_context("/"):
            return url_for(endpoint, **values)

    def _fresh_article(self):
        self.db.expire_all()
        return self.db.get(Article, self.article_id)

    def _version(self):
        return self._fresh_article().updated_at.isoformat()

    def _edit_payload(self, **overrides):
        payload = {
            "editor_user_id": str(self.admin_id),
            "draft_token": "revision-tab-1234",
            "base_updated_at": self._version(),
            "title": "Вторая версия",
            "content": "<p>Новый текст</p>",
            "slug": "revision-article",
            "category_id": str(self.category_id),
            "tags": "История, Обновление",
            "status": "published",
            "commemoration_date": "1937-10-22",
            "commemoration_type": "clergy_death",
            "profile_kind": "article",
        }
        payload.update(overrides)
        return payload

    def test_snapshot_covers_editable_article_and_structured_data(self):
        snapshot = snapshot_article(self.article)
        self.assertEqual(snapshot["schema"], 1)
        self.assertEqual(snapshot["core"]["title"], "Первая версия")
        self.assertEqual(snapshot["core"]["commemoration_date"], "1937-10-22")
        self.assertEqual(snapshot["tags"], ["История"])
        self.assertEqual(snapshot["profile"]["kind"], "person")
        self.assertEqual(snapshot["profile"]["birth_date"], "1880-01-02")
        self.assertEqual(snapshot["sources"][0]["archive_code"], "Ф.1 Оп.2")
        self.assertEqual(snapshot["relations"][0]["related_article_id"], self.related_id)

    def test_record_revision_skips_identical_snapshot(self):
        first = record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="update",
        )
        self.db.commit()
        second = record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="update",
        )
        self.db.commit()
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.db.query(ArticleRevision).count(), 1)

    def test_restore_snapshot_round_trip_restores_tags_profile_sources_and_relations(self):
        snapshot = snapshot_article(self.article)
        self.article.title = "Изменено"
        self.article.content = "<p>Совсем другой текст</p>"
        self.article.category = self.other_category
        self.article.tags = []
        self.article.profile.kind = "temple"
        self.article.sources.clear()
        self.article.outgoing_relations.clear()
        self.db.commit()

        warnings = restore_snapshot(self.db, self.article, snapshot)
        self.db.commit()
        restored = self._fresh_article()
        self.assertEqual(warnings, [])
        self.assertEqual(restored.title, "Первая версия")
        self.assertEqual(restored.category_id, self.category_id)
        self.assertEqual([tag.name for tag in restored.tags], ["История"])
        self.assertEqual(restored.profile.kind, "person")
        self.assertEqual(restored.profile.birth_date, date(1880, 1, 2))
        self.assertEqual(restored.sources[0].publication, "ВЕВ")
        self.assertEqual(restored.outgoing_relations[0].related_article_id, self.related_id)

    def test_diff_reports_metadata_and_plain_text_changes(self):
        left = snapshot_article(self.article)
        right = snapshot_article(self.article)
        right["core"]["title"] = "Другое название"
        right["core"]["content"] = "<p>Другой текст</p>"
        result = diff_snapshots(left, right)
        self.assertTrue(result["content_changed"])
        self.assertIn("-Старый текст", result["content_diff"])
        self.assertIn("+Другой текст", result["content_diff"])
        self.assertEqual(result["changes"][0]["label"], "Заголовок")

    def test_successful_legacy_edit_creates_baseline_and_new_revision(self):
        response = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data=self._edit_payload(),
        )
        self.assertEqual(response.status_code, 302, response.data[:500])
        revision_db = self.Session()
        try:
            revisions = (
                revision_db.query(ArticleRevision)
                .filter(ArticleRevision.article_id == self.article_id)
                .order_by(ArticleRevision.id.asc())
                .all()
            )
            self.assertEqual([row.reason for row in revisions], ["baseline", "update"])
            self.assertEqual(revisions[0].snapshot["core"]["title"], "Первая версия")
            self.assertEqual(revisions[1].snapshot["core"]["title"], "Вторая версия")
        finally:
            revision_db.close()

    def test_indexnow_nested_commits_do_not_consume_history_hook(self):
        path = self._url("admin.articles_edit", article_id=self.article_id)

        def history():
            self.db.expire_all()
            return self.db.query(ArticleRevision).filter_by(article_id=self.article_id).order_by(ArticleRevision.id).all()

        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            self.assertEqual(302, self.client.post(path, data=self._edit_payload()).status_code)
            rows = history()
            self.assertEqual(["baseline", "update"], [row.reason for row in rows])
            self.assertEqual(["Первая версия", "Вторая версия"], [row.snapshot["core"]["title"] for row in rows])
            self.assertEqual(self._version(), rows[-1].article_version)
            send.assert_called_once()
            send.reset_mock()
            self.assertEqual(302, self.client.post(path, data=self._edit_payload()).status_code)
            self.assertEqual(2, len(history()))
            send.assert_not_called()
            self.assertEqual(400, self.client.post(path, data=self._edit_payload(title="")).status_code)
            self.assertEqual(2, len(history()))
            send.assert_not_called()
            # Сбой необязательного SEO-снимка откатывает только его SAVEPOINT.
            with patch("services.public_content.get_public_article", side_effect=RuntimeError("synthetic snapshot failure")):
                self.assertEqual(302, self.client.post(path, data=self._edit_payload(title="Третья версия")).status_code)
            self.assertEqual(["baseline", "update", "update"], [row.reason for row in history()])
            self.assertEqual("Третья версия", history()[-1].snapshot["core"]["title"])
            send.assert_not_called()
            self.assertEqual(302, self.client.post(self._url("admin.articles_delete", article_id=self.article_id)).status_code)
            rows = history()
            self.assertEqual(["baseline", "update", "update", "delete"], [row.reason for row in rows])
            self.assertEqual("deleted", rows[-1].snapshot["core"]["status"])
            send.assert_called_once()

    def test_failed_edit_does_not_create_revision(self):
        response = self.client.post(
            self._url("admin.articles_edit", article_id=self.article_id),
            data=self._edit_payload(title=""),
        )
        self.assertNotEqual(response.status_code, 302)
        self.assertEqual(self.db.query(ArticleRevision).count(), 0)

    def test_history_and_revision_detail_render(self):
        revision = record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="baseline",
            skip_if_unchanged=False,
        )
        self.db.commit()

        history = self.client.get(self._url("admin.article_history", article_id=self.article_id))
        self.assertEqual(history.status_code, 200)
        self.assertIn("История версий".encode("utf-8"), history.data)
        self.assertIn(f"Версия #{revision.id}".encode("utf-8"), history.data)

        detail = self.client.get(
            self._url("admin.article_revision", article_id=self.article_id, revision_id=revision.id)
        )
        self.assertEqual(detail.status_code, 200)
        self.assertIn("Восстановить эту версию".encode("utf-8"), detail.data)

    def test_restore_route_keeps_current_state_then_creates_restored_revision(self):
        old_snapshot = snapshot_article(self.article)
        old_revision = record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="baseline",
            snapshot=old_snapshot,
            skip_if_unchanged=False,
        )
        self.article.title = "Текущее название"
        self.article.content = "<p>Текущее содержимое</p>"
        self.article.updated_at = datetime(2026, 9, 8, 12, 0, 0)
        record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="update",
            skip_if_unchanged=False,
        )
        self.db.commit()
        current_version = self._version()

        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post", return_value=MagicMock(status_code=200)) as send:
            response = self.client.post(
                self._url("admin.article_revision_restore", article_id=self.article_id,
                          revision_id=old_revision.id),
                data={"current_version": current_version},
            )
            expected = self.app.config["PUBLIC_BASE_URL"] + self._url(
                "public.article_detail_with_category", category_slug="history", article_slug="revision-article")
            from components.models import ArticleCitation, ArticleProfile
            profile = self.db.get(ArticleProfile, self.article_id)
            source_id = self.db.scalar(select(ArticleCitation.source_id)
                                       .where(ArticleCitation.article_id == self.article_id))
            base = self.app.config["PUBLIC_BASE_URL"]
            self.assertEqual(set(send.call_args.kwargs["json"]["urlList"]), {
                expected, base + self._url("public.person_detail", entity_slug=profile.entity.slug),
                base + self._url("public.source_catalog"),
                base + self._url("public.source_detail", source_id=source_id),
            })
        self.assertEqual(response.status_code, 302, response.data[:500])
        restored = self._fresh_article()
        self.assertEqual(restored.title, "Первая версия")
        reasons = [
            row.reason
            for row in self.db.query(ArticleRevision)
            .filter(ArticleRevision.article_id == self.article_id)
            .order_by(ArticleRevision.id.asc())
            .all()
        ]
        self.assertIn("pre_restore", reasons)
        self.assertEqual(reasons[-1], "restore")
        from components.models import UserActivity
        self.assertEqual(self.db.query(UserActivity).filter_by(
            action="article.restore", entity_id=self.article_id).count(), 1)

    def test_restore_missing_cover_generates_webp_and_rollback_removes_only_new_cover(self):
        from tempfile import TemporaryDirectory
        from PIL import Image
        from utils.image_processor import preview_image_is_valid

        with TemporaryDirectory() as folder, patch.object(config, "UPLOAD_FOLDER", folder):
            self.article.preview_image = "missing-historical.webp"
            source = record_revision(self.db, self.article, user_id=self.admin_id,
                                     username=self.admin.username, reason="baseline", skip_if_unchanged=False)
            self.article.title = "Текущая версия"
            self.article.preview_image = "current.webp"
            current_file = Path(folder) / self.article.preview_image
            Image.new("RGB", (40, 40), "red").save(current_file, "WEBP")
            self.db.commit()
            source_id = source.id
            url = self._url("admin.article_revision_restore", article_id=self.article_id, revision_id=source_id)
            version = self._version()

            def fail_after_generation(*args, **kwargs):
                if kwargs.get("reason") == "restore":
                    raise RuntimeError("synthetic rollback")
                return record_revision(*args, **kwargs)

            with patch("views.dashboard.articles.revisions.record_revision", side_effect=fail_after_generation):
                self.assertEqual(self.client.post(url, data={"current_version": version}).status_code, 302)
            self.assertEqual(self._fresh_article().preview_image, "current.webp")
            self.assertEqual(list(Path(folder).iterdir()), [current_file])
            self.assertEqual(self.client.post(url, data={"current_version": version}).status_code, 302)
            restored = self._fresh_article()
            self.assertNotEqual(restored.preview_image, "current.webp")
            self.assertTrue(preview_image_is_valid(restored.preview_image))
            with Image.open(Path(folder) / restored.preview_image) as cover:
                self.assertEqual((cover.format, cover.size), ("WEBP", (1600, 900)))
            self.assertTrue(current_file.is_file())
            self.assertEqual(self.db.get(ArticleRevision, source_id).snapshot["core"]["preview_image"], "missing-historical.webp")
            latest = self.db.query(ArticleRevision).filter_by(article_id=self.article_id).order_by(ArticleRevision.id.desc()).first()
            self.assertEqual(latest.snapshot["core"]["preview_image"], restored.preview_image)

    def test_restore_unavailable_historical_relation_rolls_back_without_success_audit(self):
        from components.models import UserActivity
        editor = User(username="revision-editor", email="revision-editor@example.test",
                      hash_password="fixture", user_data={**default_user_data(), "role": "editor"})
        self.db.add(editor)
        self.db.flush()
        self.article.author_id = editor.id
        old_revision = record_revision(self.db, self.article, user_id=editor.id,
                                       username=editor.username, reason="baseline", skip_if_unchanged=False)
        self.article.outgoing_relations.clear()
        self.related.status = "draft"
        self.article.title = "Текущая версия"
        self.db.commit()
        original_id = old_revision.id
        version = self._version()
        with self.client.session_transaction() as sess:
            sess["user_id"] = editor.id
            sess["username"] = editor.username
        with patch.object(config, "INDEXNOW_KEY", "synthetic-indexnow-key"), patch(
                "services.indexnow.requests.post") as send:
            response = self.client.post(
                self._url("admin.article_revision_restore", article_id=self.article_id, revision_id=original_id),
                data={"current_version": version},
            )
            send.assert_not_called()
        self.assertEqual(response.status_code, 302)
        restored = self._fresh_article()
        self.assertEqual(restored.title, "Текущая версия")
        self.assertEqual(restored.outgoing_relations, [])
        self.assertEqual(self.db.query(ArticleRevision).count(), 1)
        self.assertEqual(self.db.query(UserActivity).filter_by(
            action="article.restore", entity_id=self.article_id).count(), 0)

    def test_restore_route_rejects_stale_history_page(self):
        revision = record_revision(
            self.db,
            self.article,
            user_id=self.admin_id,
            username=self.admin.username,
            reason="baseline",
            skip_if_unchanged=False,
        )
        self.db.commit()
        stale = self._version()
        self.article.updated_at = datetime(2026, 9, 9, 13, 0, 0)
        self.db.commit()

        response = self.client.post(
            self._url(
                "admin.article_revision_restore",
                article_id=self.article_id,
                revision_id=revision.id,
            ),
            data={"current_version": stale},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._fresh_article().title, "Первая версия")
        self.assertEqual(self.db.query(ArticleRevision).count(), 1)
        from components.models import UserActivity
        self.assertEqual(self.db.query(UserActivity).filter_by(
            action="article.restore", entity_id=self.article_id).count(), 0)


class ArticleRevisionStaticTests(unittest.TestCase):
    def test_revision_migration_extends_current_head(self):
        migration = (ROOT / "alembic/versions/b7c2e91d4f30_add_article_revisions.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "a6f4c8d9e210"', migration)
        self.assertIn('"article_revisions"', migration)

    def test_editor_exposes_history_and_persistent_conflict_recovery(self):
        source = (ROOT / "static/js/article-revisions.js").read_text(encoding="utf-8")
        self.assertIn("История версий", source)
        self.assertIn("article-conflict-recovery", source)
        self.assertIn("MutationObserver", source)

    def test_restore_route_is_post_only(self):
        router = (ROOT / "views/dashboard/articles/router.py").read_text(encoding="utf-8")
        self.assertIn("ArticleRevisionRestoreView", router)
        revisions = (ROOT / "views/dashboard/articles/revisions.py").read_text(encoding="utf-8")
        self.assertIn("def post(self, current_user, db_session, article_id, revision_id)", revisions)


if __name__ == "__main__":
    unittest.main()

