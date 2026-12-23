"""Миграция, конкуренция, прогретый Redis и восстановление версий."""
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from app import create_app
from components.models import ArchiveClassification, ArchivePage, ArchivePageRevision, ResearchSource, User, UserActivity
from database import engine
from services.archive_classification import set_document_visibility
from services.archive_pages import change_page_visibility, replace_page_scan, scan_info
from services.public_sources import public_research_source_ids
from setting import config
from test_archive_pages import sample_scan
from a025_acceptance_fixtures import _pg_args


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL/Redis")
class ArchivePublicationPostgresTests(unittest.TestCase):
    def test_existing_pages_migration_concurrent_replace_publication_and_restore(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, ("127.0.0.1", "localhost", "::1"))
        name, restored = ("vrn_a0703_" + uuid4().hex for _ in range(2))
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    cfg = Config("alembic.ini")
                    command.upgrade(cfg, "a0702_archive_classification")
                    old, new = sample_scan(), sample_scan("JPEG", (40, 30))
                    with Session(target) as db:
                        users = [User(username=f"admin-{i}", email=f"fixture-{i}@example.test",
                                      hash_password="fixture-disabled", user_data={"role": "admin"}) for i in range(2)]
                        source = ResearchSource(title="Независимый синтетический источник", source_type="archive",
                                                fingerprint=uuid4().hex, archive_code="Ф. 1")
                        db.add_all([*users, source])
                        db.commit()
                        ids, source_id = [u.id for u in users], source.id
                        # Заполненная база предыдущей миграции: модели отражены без новых колонок.
                        metadata = sa.MetaData()
                        pages = sa.Table("archive_pages", metadata, autoload_with=target)
                        classification = sa.Table("archive_classifications", metadata, autoload_with=target)
                        db.execute(classification.insert().values(source_id=source_id, kind="metric", version=1))
                        import datetime
                        page_id = db.scalar(pages.insert().values(source_id=source_id, locator="С. 12", position=1,
                            is_public=True, created_at=datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
                            **scan_info(BytesIO(old))).returning(pages.c.id))
                        db.commit()
                    command.upgrade(cfg, "head")
                    command.check(cfg)
                    with Session(target) as db:
                        self.assertFalse(db.get(ArchiveClassification, source_id).is_public)
                        self.assertEqual((1, old), (db.get(ArchivePage, page_id).revision, db.get(ArchivePage, page_id).scan_data))
                    app = create_app()
                    app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True,
                                      CACHE_KEY_PREFIX="a0703-" + uuid4().hex)
                    with Session(target, expire_on_commit=False) as reader, patch(
                            "components.decorators.db.db_session", reader):
                        client = app.test_client()
                        base = app.config["PUBLIC_BASE_URL"]
                        detail = f"/sources/{source_id}/"
                        image = f"/sources/{source_id}/pages/{page_id}/image"
                        self.assertEqual(404, client.get(detail, base_url=base).status_code)
                        with Session(target) as writer:
                            set_document_visibility(writer, ids[0], source_id, public=True, expected_version=1)
                            writer.commit()
                        for _ in range(2):
                            self.assertEqual(200, client.get(detail, base_url=base).status_code)
                            self.assertEqual(old, client.get(image, base_url=base).data)
                            self.assertEqual(set(), public_research_source_ids(reader, {source_id}))
                        reader.rollback()
                        barrier = Barrier(2)
                        def worker(actor):
                            with Session(target) as db:
                                barrier.wait(timeout=10)
                                try:
                                    changed = replace_page_scan(db, actor, source_id, page_id, expected_revision=1,
                                                                reason="Синтетическое исправление", stream=BytesIO(new))
                                    db.commit()
                                    return changed
                                except ValueError:
                                    db.rollback()
                                    return False
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            self.assertEqual(1, sum(pool.map(worker, ids)))
                        self.assertEqual(404, client.get(image, base_url=base).status_code)
                        self.assertNotIn(f"{detail}pages/".encode(), client.get(detail, base_url=base).data)
                        with Session(target) as writer:
                            with self.assertRaises(ValueError):
                                change_page_visibility(writer, ids[1], source_id, page_id, public=True, expected_revision=1)
                            writer.rollback()
                            change_page_visibility(writer, ids[1], source_id, page_id, public=True, expected_revision=2)
                            writer.commit()
                        self.assertEqual(new, client.get(image, base_url=base).data)
                        reader.rollback()
                        with Session(target) as writer:
                            set_document_visibility(writer, ids[0], source_id, public=False, expected_version=2)
                            writer.commit()
                        self.assertEqual(404, client.get(detail, base_url=base).status_code)
                        self.assertEqual(404, client.get(image, base_url=base).status_code)
                    with Session(target) as db:
                        self.assertEqual(1, db.query(ArchivePageRevision).count())
                        self.assertEqual(1, db.query(UserActivity).filter_by(action="archive.page.replace").count())
                        self.assertEqual(old, db.get(ArchivePageRevision, (page_id, 1)).scan_data)
                        self.assertEqual(new, db.get(ArchivePage, page_id).scan_data)
                    env = {**os.environ, "PGPASSWORD": str(config.DB_PASSWORD)}
                    dump = subprocess.run(_pg_args("pg_dump", "--format=c", "--no-owner", "--no-acl", name),
                                          env=env, capture_output=True, check=True, timeout=120).stdout
                    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.execute(sa.text(f'CREATE DATABASE "{restored}"'))
                    try:
                        subprocess.run(_pg_args("pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                                                "--dbname", restored), env=env, input=dump,
                                       capture_output=True, check=True, timeout=120)
                        with patch.object(config, "DB_NAME", restored):
                            clone = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                            try:
                                with Session(clone) as db:
                                    previous = db.get(ArchivePageRevision, (page_id, 1))
                                    current = db.get(ArchivePage, page_id)
                                    self.assertEqual((old, new), (previous.scan_data, current.scan_data))
                                    self.assertEqual((sha256(old).hexdigest(), sha256(new).hexdigest()),
                                                     (previous.sha256, current.sha256))
                                    self.assertFalse(db.get(ArchiveClassification, source_id).is_public)
                            finally:
                                clone.dispose()
                    finally:
                        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                            conn.execute(sa.text(f'DROP DATABASE "{restored}"'))
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg, "a0702_archive_classification")
                    print(f"A0703 PostgreSQL: migration preserved, concurrent replace=PASS, stale publish=PASS, "
                          f"warm revoke=PASS, two SHA256=PASS, backup={len(dump)} bytes, downgrade_guard=PASS")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))
