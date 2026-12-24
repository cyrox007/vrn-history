"""Приёмка переноса ролей на заполненной синтетической базе PostgreSQL."""
import os
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash
from flask import url_for

from app import create_app

from components.models import User, Article, UserActivity
from database import engine
from scripts.normalize_user_roles import run
from setting import config


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class UserRoleColumnPostgresTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.name = "vrn_u016_roles_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{self.name}"'))
        self.name_patch = patch.object(config, "DB_NAME", self.name)
        self.name_patch.start()
        self.target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
        self.cfg = Config("alembic.ini")
        self.addCleanup(self.cleanup_database)
        command.upgrade(self.cfg, "a0703_archive_public_history")

    def cleanup_database(self):
        self.target.dispose()
        self.name_patch.stop()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'DROP DATABASE "{self.name}"'))

    def seed(self, profiles):
        with self.target.begin() as conn:
            users = sa.Table("users", sa.MetaData(), autoload_with=conn)
            ids = [
                conn.scalar(users.insert().values(
                    username=f"legacy-{i}", email=f"legacy-{i}@example.test",
                    hash_password=f"fixture-hash-{i}", user_data=profile, session_version=i,
                    is_blocked=(i == 1), must_change_password=(i == 2),
                ).returning(users.c.id))
                for i, profile in enumerate(profiles)
            ]
            return ids

    def snapshot(self):
        with self.target.connect() as conn:
            return conn.execute(sa.text("""
                SELECT id, username, email, hash_password, user_data, is_blocked,
                       must_change_password, session_version FROM users ORDER BY id
            """)).all()

    def test_round_trip_preserves_accounts_authorship_audit_and_inactive_roles(self):
        profiles = [
            {"role": "admin", "firstname": "Автор", "extra": {"role": "не роль аккаунта", "n": 123}},
            {"role": "editor", "avatar": "старый"},
            {"firstname": "Без роли"}, {"role": "Admin"}, {"role": False},
            {"role": 0}, {"role": None}, {"role": ["editor"]}, {"role": {"role": "admin"}},
            ["старые метаданные"], "admin", None, {}, {"role": "editor"},
        ]
        ids = self.seed(profiles)
        with self.target.begin() as conn:
            articles = sa.Table("articles", sa.MetaData(), autoload_with=conn)
            activity = sa.Table("user_activity", sa.MetaData(), autoload_with=conn)
            now = datetime.now()
            # Действительные синтетические хеши записаны ещё в старую схему.
            for user_id in (ids[0], ids[3], ids[-1]):
                conn.execute(sa.text("UPDATE users SET hash_password=:value WHERE id=:id"),
                             {"value": generate_password_hash("synthetic-migration-password"), "id": user_id})
            article_id = conn.scalar(articles.insert().values(
                title="Историческая статья", slug="u016-migration",
                content="<p>Сохранить</p>", status="published", author_id=ids[0],
                created_at=now, updated_at=now,
            ).returning(articles.c.id))
            activity_id = conn.scalar(activity.insert().values(
                user_id=ids[0], username="legacy-0", action="user.role",
                changes={"role_after": "admin"}, created_at=now,
            ).returning(activity.c.id))
        before = self.snapshot()
        command.upgrade(self.cfg, "head")
        command.check(self.cfg)
        with Session(self.target) as db:
            rows = db.scalars(sa.select(User).order_by(User.id)).all()
            self.assertEqual([u.role for u in rows], ["admin", "editor"] + [None] * 11 + ["editor"])
            for index, row in enumerate(rows):
                expected = profiles[index]
                if isinstance(expected, dict) and "role" in expected:
                    expected = dict(expected)
                    old_role = expected.pop("role")
                    if old_role not in ("admin", "editor"):
                        expected["_u016_legacy_role"] = old_role
                self.assertEqual(row.user_data, expected)
                self.assertEqual((row.id, row.username, row.email, row.hash_password,
                                  row.is_blocked, row.must_change_password, row.session_version),
                                 (*before[index][:4], *before[index][5:]))
            self.assertTrue(rows[0].has_access)
            self.assertFalse(rows[1].has_access)
            self.assertEqual(db.get(Article, article_id).author_id, ids[0])
            self.assertEqual(db.get(Article, article_id).content, "<p>Сохранить</p>")
            self.assertEqual(db.get(UserActivity, activity_id).changes, {"role_after": "admin"})
            self.assertEqual(db.query(UserActivity).count(), 1)
            self.assertEqual([u.id for u in User.get_users(db, role="admin")[0]], [ids[0]])
            self.assertEqual([u.id for u in User.get_users(db, role="unassigned", per_page=100)[0]], ids[2:13])
            db.rollback()
        # Вход через штатную форму на реально обновлённой базе, а не только
        # проверка ORM-свойств. Действительный пароль не выдаёт отсутствующую роль.
        app = create_app()
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, CACHE_KEY_PREFIX="u016-" + uuid4().hex)
        with app.test_request_context("/"):
            login_path = url_for("auth.login")
            users_path = url_for("admin.users_list")
        with Session(self.target, expire_on_commit=False) as db, \
                patch("components.decorators.db.db_session", db), \
                patch("components.decorators.auth.db_session", db):
            for index, expected in ((0, 302), (13, 302), (3, 401)):
                client = app.test_client()
                response = client.post(login_path, data={
                    "username_or_email": f"legacy-{index}", "password": "synthetic-migration-password",
                })
                self.assertEqual(response.status_code, expected)
                with client.session_transaction() as cookie:
                    if expected == 302:
                        self.assertEqual(cookie["user_id"], ids[index])
                        self.assertEqual(cookie["session_version"], index)
                    else:
                        self.assertNotIn("user_id", cookie)
                self.assertEqual(client.get(users_path).status_code, 200 if index == 0 else 302)
        # Отказ CHECK, даже при прямой записи без ORM-валидатора.
        with self.assertRaises(sa.exc.IntegrityError):
            with self.target.begin() as conn:
                conn.execute(sa.text("UPDATE users SET role='guest' WHERE id=:id"), {"id": ids[2]})
        command.upgrade(self.cfg, "head")  # повторный upgrade не меняет данные
        command.downgrade(self.cfg, "a0703_archive_public_history")
        self.assertEqual(self.snapshot(), before)
        command.upgrade(self.cfg, "head")
        with Session(self.target) as db:
            mapping = {i: None for i in ids[2:13]}
            mapping[ids[3]] = "editor"
            result = run(db, mapping, apply=True)
            self.assertTrue(result["ready"])
            self.assertEqual(result["updated"], 1)
            db.commit()
            self.assertEqual(db.get(User, ids[3]).user_data, {"_u016_legacy_role": "Admin"})
            result = run(db, mapping, apply=True)
            self.assertEqual(result["updated"], 0)
            db.rollback()
        command.downgrade(self.cfg, "a0703_archive_public_history")
        downgraded = self.snapshot()
        self.assertEqual(downgraded[3][4], {"role": "editor", "_u016_legacy_role": "Admin"})
        command.upgrade(self.cfg, "head")
        command.check(self.cfg)
        with Session(self.target) as db:
            self.assertEqual(db.get(User, ids[3]).role, "editor")
            self.assertEqual(db.get(User, ids[3]).user_data, {"_u016_legacy_role": "Admin"})

    def test_ambiguous_migration_rolls_back_schema_and_data(self):
        (user_id,) = self.seed([{"role": "unknown", "_u016_legacy_role": "посторонний ключ"}])
        before = self.snapshot()
        with self.assertRaises(RuntimeError):
            command.upgrade(self.cfg, "head")
        self.assertNotIn("role", {c["name"] for c in sa.inspect(self.target).get_columns("users")})
        self.assertEqual(self.snapshot(), before)
        with self.target.begin() as conn:
            conn.execute(sa.text("UPDATE users SET user_data=CAST(:data AS json) WHERE id=:id"),
                         {"data": '{"role":"unknown","role":"editor","other":7}', "id": user_id})
        with self.assertRaises(RuntimeError):
            command.upgrade(self.cfg, "head")
        self.assertNotIn("role", {c["name"] for c in sa.inspect(self.target).get_columns("users")})

    def test_migration_preserves_exact_numeric_and_nested_json(self):
        (user_id,) = self.seed([{}])
        original = '{"role":"editor","extra":{"n":0.1234567890123456789012345,"x":1,"x":2}}'
        with self.target.begin() as conn:
            conn.execute(sa.text("UPDATE users SET user_data=CAST(:data AS json) WHERE id=:id"),
                         {"data": original, "id": user_id})
            opaque = conn.scalar(sa.text("SELECT (user_data->'extra')::text FROM users"))
        command.upgrade(self.cfg, "head")
        with self.target.connect() as conn:
            self.assertEqual(conn.scalar(sa.text("SELECT (user_data->'extra')::text FROM users")), opaque)
        command.downgrade(self.cfg, "a0703_archive_public_history")
        with self.target.connect() as conn:
            self.assertEqual(conn.scalar(sa.text("SELECT (user_data->'extra')::text FROM users")), opaque)

    def test_unrepresentable_downgrade_leaves_column_and_profile_unchanged(self):
        (user_id,) = self.seed([{"role": "admin"}])
        command.upgrade(self.cfg, "head")
        with Session(self.target) as db:
            user = db.get(User, user_id)
            user.user_data = ["не объект"]
            db.commit()
        with self.assertRaises(RuntimeError):
            command.downgrade(self.cfg, "a0703_archive_public_history")
        with Session(self.target) as db:
            user = db.get(User, user_id)
            self.assertEqual(user.role, "admin")
            self.assertEqual(user.user_data, ["не объект"])
