"""Проверка явного назначения ролей на ORM; без доступа к рабочей базе."""
import json
from io import StringIO
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from components.models import User, Article, UserActivity
from database import Base
from scripts.normalize_user_roles import main, read_mapping, run


def exercise_role_normalization(case, engine):
    with Session(engine) as db:
        legacy = User(username="legacy-u01", email="legacy-u01@example.test", hash_password="fixture",
                      user_data={"firstname": "Автор", "extra": {"unchanged": 7}})
        unknown = User(username="unknown-u01", email="unknown-u01@example.test", hash_password="fixture2",
                       user_data={"_u016_legacy_role": "unknown", "firstname": "Редактор"})
        editor = User(username="editor-u01", email="editor-u01@example.test", hash_password="fixture3",
                      role="editor", user_data={"firstname": "Явный"})
        article = Article(title="Исходный текст", slug="u01-legacy", status="published",
                          content="<p>Сохранить</p>", author=legacy)
        db.add_all([legacy, unknown, editor, article]); db.commit()
        lid, uid, eid, aid = legacy.id, unknown.id, editor.id, article.id
        original = (article.content, article.author_id, article.slug)
        original_user_data = legacy.user_data.copy()
        writes = []
        def capture(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
                writes.append(statement)
        event.listen(engine, "before_cursor_execute", capture)
        try:
            from services.archive_research_review import archive_admin
            from services.research_review import article_actor
            with case.assertRaises(PermissionError):
                archive_admin(db, lid)
            with case.assertRaises(PermissionError):
                article_actor(db, lid, db.get(Article, aid))
            empty = run(db)
            case.assertFalse(empty["ready"])
            case.assertEqual(empty["unresolved"], [lid, uid])
            mapping = {lid: "admin", uid: "editor"}
            dry = run(db, mapping)
            case.assertTrue(dry["ready"])
            case.assertEqual(dry["updated"], 0)
            case.assertEqual((dry["admin_after"], dry["editor_after"]), (1, 2))
            case.assertEqual(writes, [])
            denied = run(db, {lid: "admin", uid: None})
            case.assertTrue(denied["ready"])
            case.assertEqual(denied["left_unassigned"], [uid])
            case.assertEqual(denied["planned"], [{"id": lid, "role": "admin"}])
            case.assertEqual(writes, [])
            bad = run(db, {lid: "editor", uid: "editor"}, apply=True)
            case.assertFalse(bad["ready"])
            case.assertEqual(writes, [])
            conflict = run(db, {**mapping, eid: "admin"}, apply=True)
            case.assertFalse(conflict["ready"])
            case.assertEqual(conflict["conflicting_explicit_roles"], [eid])
            case.assertEqual(writes, [])
            with case.assertRaises(ValueError):
                run(db, {**mapping, 9999999: "admin"}, apply=True)
            case.assertEqual(writes, [])
            db.rollback()
            result = run(db, mapping, apply=True)
            case.assertEqual(result["planned"], dry["planned"])
            case.assertEqual(result["updated"], 2)
            db.rollback()  # авария до commit не должна давать доступ.
            db.expire_all()
            case.assertIsNone(db.get(User, lid).role)
            case.assertEqual(db.query(UserActivity).count(), 0)
            case.assertIsNone(db.get(User, uid).role)
            case.assertEqual(db.get(User, lid).user_data, original_user_data)
            result = run(db, mapping, apply=True)
            case.assertTrue(result["ready"])
            db.commit()
            db.expire_all()
            case.assertEqual(db.get(User, lid).user_data, original_user_data)
            case.assertEqual(db.get(User, uid).user_data, {"_u016_legacy_role": "unknown", "firstname": "Редактор"})
            case.assertEqual(db.get(User, eid).user_data, {"firstname": "Явный"})
            case.assertEqual([db.get(User, i).role for i in [lid, uid, eid]], ["admin", "editor", "editor"])
            case.assertEqual(db.get(User, lid).hash_password, "fixture")
            case.assertTrue(archive_admin(db, lid).is_admin)
            case.assertEqual(article_actor(db, lid, db.get(Article, aid)).id, lid)
            case.assertEqual((db.get(Article, aid).content, db.get(Article, aid).author_id, db.get(Article, aid).slug), original)
            case.assertEqual(db.query(UserActivity).filter_by(action="user.role").count(), 2)
            case.assertEqual(db.query(UserActivity).filter_by(action="user.sessions.revoke").count(), 2)
            writes.clear()
            repeat = run(db, mapping, apply=True)
            case.assertTrue(repeat["ready"])
            case.assertEqual(repeat["updated"], 0)
            case.assertEqual(repeat["planned"], [])
            case.assertEqual(writes, [])
        finally:
            event.remove(engine, "before_cursor_execute", capture)


class UserRoleNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_dry_apply_rollback_preserve_author_and_explicit_roles(self):
        exercise_role_normalization(self, self.engine)

    def test_malformed_profile_requires_manual_action(self):
        with Session(self.engine) as db:
            broken = User(username="bad-role", email="bad-role@example.test", hash_password="fixture",
                          user_data=["historical data"])
            db.add(broken); db.commit()
            result = run(db, {broken.id: "admin"}, apply=True)
            self.assertFalse(result["ready"])
            self.assertEqual(result["malformed_profiles"], [broken.id])
            self.assertEqual(broken.user_data, ["historical data"])

    def test_mapping_file_rejects_duplicate_and_unknown_roles(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "roles.json"
            for value in ('{"1":"admin","1":"editor"}', '{"0":"admin"}', '{"01":"admin"}',
                          '{"1":"Admin"}', '{"1":false}', '{"1":[]}', '[]'):
                with self.subTest(value=value):
                    p.write_text(value, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        read_mapping(p)
            p.write_text(json.dumps({"1": "admin", "2": "editor", "3": None}), encoding="utf-8")
            self.assertEqual(read_mapping(p), {1: "admin", 2: "editor", 3: None})

    def test_cli_default_dry_apply_requires_explicit_map_and_idempotent(self):
        with Session(self.engine) as db:
            user = User(username="cli-role", email="cli-role@example.test", hash_password="fixture",
                        user_data={"firstname": "Автор"})
            db.add(user); db.commit()
            user_id = user.id
        def invoke(args):
            output = StringIO()
            with patch("scripts.normalize_user_roles.SessionFactory", side_effect=lambda: Session(self.engine)), \
                 patch("sys.argv", ["normalize_user_roles", *args]), redirect_stdout(output):
                code = main()
            return code, json.loads(output.getvalue())
        code, result = invoke([])
        self.assertEqual(code, 2)
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["unresolved"], [user_id])
        with patch("scripts.normalize_user_roles.SessionFactory") as factory, \
             patch("sys.argv", ["normalize_user_roles", "--apply"]), redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            factory.assert_not_called()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "roles.json"
            p.write_text(json.dumps({str(user_id): "admin"}), encoding="utf-8")
            code, dry = invoke(["--mapping", str(p)])
            self.assertEqual(code, 0)
            self.assertEqual(dry["updated"], 0)
            with Session(self.engine) as db:
                self.assertIsNone(db.get(User, user_id).role)
            code, result = invoke(["--mapping", str(p), "--apply"])
            self.assertEqual(code, 0)
            self.assertEqual(result["updated"], 1)
            with Session(self.engine) as db:
                self.assertEqual(db.get(User, user_id).role, "admin")
            code, repeat = invoke(["--mapping", str(p), "--apply"])
            self.assertEqual(code, 0)
            self.assertEqual(repeat["updated"], 0)
