"""Независимые транзакции импорта и классификации на PostgreSQL."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from components.models import ArchiveClassification, ArchivePage, ResearchSource, User, UserActivity
from database import engine
from services.archive_classification import save_classification
from services.archive_import import run, prepare_manifest
from setting import config
from test_archive_pages import sample_scan


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL/Redis")
class ArchiveImportPostgresTests(unittest.TestCase):
    def test_migration_races_bounded_plan_and_operator_revocation(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, ("127.0.0.1", "localhost", "::1"))
        name = "vrn_a0702_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name), TemporaryDirectory() as work:
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    cfg = Config("alembic.ini")
                    command.upgrade(cfg, "a0701_archive_pages")
                    with Session(target) as db:
                        admins = [User(username=f"admin-{n}", email=f"fixture-{n}@example.test",
                                       hash_password="fixture-disabled", user_data={"role": "admin"}) for n in range(2)]
                        source = ResearchSource(title="Синтетический архив", source_type="archive",
                                                fingerprint=uuid4().hex, archive_code="Ф. 1")
                        db.add_all([*admins, source])
                        db.commit()
                        ids = [row.id for row in admins]
                        source_id = source.id
                        original = (source.title, source.archive_code, source.fingerprint, source.updated_at)
                    command.upgrade(cfg, "head")
                    command.check(cfg)
                    data = sample_scan()
                    path = Path(work) / "manifest.json"
                    (path.parent / "page.png").write_bytes(data)
                    rows = [dict(locator=str(i + 1), position=i + 1, file="page.png",
                                 sha256=sha256(data).hexdigest()) for i in range(50)]
                    path.write_text(json.dumps({"source_id": source_id, "pages": rows}))
                    cli = [sys.executable, "-m", "scripts.import_archive_pages"]
                    env = {**os.environ, "DB_NAME": name}
                    args = ["--actor-id", str(ids[0]), "--manifest", str(path)]
                    for options in ([], ["--dry-run"]):
                        result = subprocess.run(cli + args + options, env=env, capture_output=True,
                                                text=True, timeout=30)
                        self.assertEqual(0, result.returncode, result.stderr)
                        self.assertEqual(50, json.loads(result.stdout)["new"])
                    for invalid in ([], args + ["--dry-run", "--apply"]):
                        result = subprocess.run(cli + invalid, env=env, capture_output=True, timeout=30)
                        self.assertEqual(2, result.returncode)
                    with Session(target) as db:
                        self.assertEqual(0, db.query(ArchivePage).count())
                    queries = []
                    def observe(conn, cursor, statement, params, context, many):
                        queries.append(statement.lstrip().split()[0].upper())
                    sa.event.listen(target, "before_cursor_execute", observe)
                    try:
                        with Session(target) as db:
                            plan = run(db, actor_id=ids[0], manifest_path=path)
                            self.assertEqual(50, plan["new"])
                    finally:
                        sa.event.remove(target, "before_cursor_execute", observe)
                    self.assertFalse({"INSERT", "UPDATE", "DELETE"} & set(queries))
                    self.assertLessEqual(queries.count("SELECT"), 4)
                    barrier = Barrier(2)
                    def worker(actor):
                        with Session(target) as db:
                            barrier.wait(timeout=10)
                            try:
                                result = run(db, actor_id=actor, manifest_path=path, apply=True)
                                db.commit()
                                return result["created"]
                            except sa.exc.IntegrityError:
                                db.rollback()
                                return 0
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        self.assertEqual(50, sum(pool.map(worker, ids)))
                    result = subprocess.run(cli + args + ["--apply"], env=env, capture_output=True,
                                            text=True, timeout=30)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(50, json.loads(result.stdout)["unchanged"])
                    with Session(target) as db:
                        self.assertEqual(50, db.query(ArchivePage).count())
                        self.assertEqual(50, db.query(UserActivity).filter_by(action="archive.page.create").count())
                        repeat = run(db, actor_id=ids[0], manifest_path=path, apply=True)
                        self.assertEqual((0, 50), (repeat["created"], repeat["unchanged"]))
                        db.commit()
                        self.assertTrue(save_classification(db, ids[0], source_id, {"kind":"metric"}, expected_version=0))
                        db.commit()
                    barrier = Barrier(2)
                    def classify(pair):
                        actor, kind = pair
                        with Session(target) as db:
                            barrier.wait(timeout=10)
                            try:
                                saved = save_classification(db, actor, source_id, {"kind":kind}, expected_version=1)
                                db.commit()
                                return saved
                            except ValueError:
                                db.rollback()
                                return False
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        self.assertEqual(1, sum(pool.map(classify, zip(ids, ("map", "photo")))))
                    def revoke(path):
                        prepared = prepare_manifest(path)
                        with Session(target) as other:
                            other.get(User, ids[0]).user_data = {"role": "editor"}
                            other.commit()
                        return prepared
                    with Session(target) as db, patch("services.archive_import.prepare_manifest", side_effect=revoke):
                        with self.assertRaises(PermissionError):
                            run(db, actor_id=ids[0], manifest_path=path, apply=True)
                        db.rollback()
                    with Session(target) as db:
                        row = db.get(ArchiveClassification, source_id)
                        source = db.get(ResearchSource, source_id)
                        self.assertEqual(2, row.version)
                        self.assertEqual(original, (source.title, source.archive_code, source.fingerprint, source.updated_at))
                        self.assertEqual(2, db.query(UserActivity).filter_by(action="archive.source.classify").count())
                        self.assertEqual(50, db.query(ArchivePage).count())
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg, "a0701_archive_pages")
                    print(f"A0702 PostgreSQL: 50 pages, preview SELECT={queries.count('SELECT')}, "
                          "DML=0, concurrent import/classification=PASS, role revocation=PASS, downgrade_guard=PASS")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))
