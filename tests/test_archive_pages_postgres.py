"""Миграция, конкуренция и резервирование сканов на отдельном PostgreSQL."""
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
from components.models import ArchivePage, Article, ArticleCitation, ResearchSource, UserActivity
from database import engine
from services.archive_pages import add_page, change_page_visibility, scan_bytes
from setting import config
from test_archive_pages import sample_scan
from a025_acceptance_fixtures import _pg_args, seed_legacy_admin_ids


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL/Redis")
class ArchivePagePostgresTests(unittest.TestCase):
    def test_existing_archive_migration_concurrency_and_dump_restore(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, ("localhost", "127.0.0.1", "::1"))
        name = "vrn_archive70_" + uuid4().hex
        restored = "vrn_archive70_restore_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    cfg = Config("alembic.ini")
                    command.upgrade(cfg, "c01_u013_merge")
                    with Session(target) as db:
                        ids = seed_legacy_admin_ids(db, (f"archive-admin-{i}" for i in range(2)))
                        source = ResearchSource(title="Лабораторный источник", source_type="archive",
                                                archive_code="Ф. 1 Оп. 2", fingerprint=uuid4().hex)
                        article = Article(title="Лабораторная статья", slug="archive70-pg", status="published",
                                          content="<p>Исходный архивный текст</p>", author_id=ids[0])
                        citation = ArticleCitation(source=source, article=article, pages="12")
                        db.add(citation)
                        db.commit()
                        source_id, article_id, citation_id = source.id, article.id, citation.id
                        original = (article.content, article.created_at, article.updated_at, article.author_id)
                    command.upgrade(cfg, "head")
                    archive_bytes = sample_scan("PNG", (900, 1200))
                    barrier = Barrier(2)
                    def upload(actor_id):
                        with Session(target) as db:
                            barrier.wait(timeout=10)
                            try:
                                page = add_page(db, actor_id, source_id, locator="12", position=1,
                                                stream=BytesIO(archive_bytes))
                                page_id = page.id
                                db.commit()
                                return page_id
                            except sa.exc.IntegrityError:
                                db.rollback()
                                return None
                    with ThreadPoolExecutor(max_workers=2) as workers:
                        result = list(workers.map(upload, ids))
                    self.assertEqual(1, sum(value is not None for value in result))
                    page_id = next(value for value in result if value is not None)
                    with Session(target) as db:
                        self.assertEqual(1, db.query(ArchivePage).count())
                        self.assertEqual(1, db.query(UserActivity).filter_by(action="archive.page.create").count())
                        self.assertIsNone(scan_bytes(db, source_id, page_id))
                        self.assertTrue(change_page_visibility(db, ids[0], source_id, page_id, public=True, expected_revision=1))
                        private = add_page(db, ids[0], source_id, locator="13", position=2,
                                           stream=BytesIO(sample_scan("JPEG", (100, 100))))
                        private_id = private.id
                        db.commit()
                        self.assertEqual(archive_bytes, scan_bytes(db, source_id, page_id).scan_data)
                        self.assertIsNone(scan_bytes(db, source_id, private_id))
                        page = db.get(ArchivePage, page_id)
                        self.assertEqual(sha256(archive_bytes).hexdigest(), page.sha256)
                        article = db.get(Article, article_id)
                        self.assertEqual(original, (article.content, article.created_at, article.updated_at, article.author_id))
                        self.assertEqual("12", db.get(ArticleCitation, citation_id).pages)

                    env = {**os.environ, "PGPASSWORD": str(config.DB_PASSWORD)}
                    dump = subprocess.run(_pg_args("pg_dump", "--format=c", "--no-owner", "--no-acl", name),
                                          env=env, capture_output=True, check=True, timeout=120).stdout
                    self.assertGreater(len(dump), 100)
                    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.execute(sa.text(f'CREATE DATABASE "{restored}"'))
                    try:
                        subprocess.run(_pg_args("pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                                                "--dbname", restored), env=env, input=dump,
                                       capture_output=True, check=True, timeout=120)
                        with patch.object(config, "DB_NAME", restored):
                            clone = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                            try:
                                app = create_app()
                                app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True,
                                                  CACHE_KEY_PREFIX="archive70-restore-" + uuid4().hex)
                                with Session(clone, expire_on_commit=False) as db, patch(
                                        "components.decorators.db.db_session", db):
                                    client = app.test_client()
                                    base_url = app.config["PUBLIC_BASE_URL"]
                                    path = f"/sources/{source_id}/pages/{page_id}/image"
                                    article_url = "/article/archive70-pg"
                                    for _ in range(2):
                                        response = client.get(path, base_url=base_url)
                                        self.assertEqual(200, response.status_code)
                                        self.assertEqual(archive_bytes, response.data)
                                        self.assertIn("no-store", response.headers["Cache-Control"])
                                        response = client.get(article_url, base_url=base_url)
                                        self.assertEqual(200, response.status_code)
                                        self.assertIn(path.removesuffix("image").encode(), response.data)
                                    self.assertEqual(404, client.get(
                                        f"/sources/{source_id}/pages/{private_id}/image", base_url=base_url).status_code)
                                    self.assertEqual(2, db.query(ArchivePage).count())
                                    self.assertEqual(2, db.query(UserActivity).filter_by(action="archive.page.create").count())
                                    source_path = f"/sources/{source_id}/"
                                    for _ in range(2):
                                        self.assertIn(f"{source_path}pages/".encode(),
                                                      client.get(source_path, base_url=base_url).data)
                                    with Session(clone) as writer:
                                        change_page_visibility(writer, ids[0], source_id, page_id, public=False, expected_revision=1)
                                        writer.commit()
                                    self.assertEqual(404, client.get(path, base_url=base_url).status_code)
                                    self.assertNotIn(f"{source_path}pages/".encode(),
                                                     client.get(source_path, base_url=base_url).data)
                                    with Session(clone) as writer:
                                        change_page_visibility(writer, ids[0], source_id, page_id, public=True, expected_revision=1)
                                        writer.commit()
                                    self.assertIn(f"{source_path}pages/".encode(),
                                                  client.get(source_path, base_url=base_url).data)
                                    with Session(clone) as writer:
                                        writer.delete(writer.get(ArticleCitation, citation_id))
                                        writer.commit()
                                    self.assertEqual(404, client.get(path, base_url=base_url).status_code)
                                    self.assertNotIn(path.removesuffix("image").encode(),
                                                     client.get(article_url, base_url=base_url).data)
                                    article = db.get(Article, article_id)
                                    self.assertEqual(original, (article.content, article.created_at, article.updated_at, article.author_id))
                                    self.assertEqual(sha256(archive_bytes).hexdigest(), db.get(ArchivePage, page_id).sha256)
                            finally:
                                clone.dispose()
                    finally:
                        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                            conn.execute(sa.text(f'DROP DATABASE "{restored}"'))
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg, "c01_u013_merge")
                    with Session(target) as db:
                        self.assertEqual(2, db.query(ArchivePage).count())
                    print(f"ARCHIVE70_PG_RESTORE bytes={len(dump)} scan_sha256={sha256(archive_bytes).hexdigest()} "
                          "duplicate_race=PASS restored_http=PASS warm_revocation=PASS downgrade_guard=PASS")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_pre_djvu_backup_upgrade_and_shared_original(self):
        from components.models import ArchiveDjVuDocument, User
        from services.archive_pages import djvu_original
        from a025_acceptance_fixtures import seed_legacy_archive_page
        from djvu_fixture import synthetic_djvu
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, ("localhost", "127.0.0.1", "::1"))
        name, restored = ("vrn_a18_" + uuid4().hex for _ in range(2))
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for dbname in (name, restored):
                conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
        try:
            cfg = Config("alembic.ini")
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(cfg, "a17_discussion")
                    original = sample_scan()
                    with Session(target) as db:
                        admin = User.create_user(db,"legacy-a18", "legacy-a18@example.test", "synthetic-password", role="admin")
                        source = ResearchSource(title="Legacy A18", source_type="archive", fingerprint=uuid4().hex)
                        db.add(source);db.flush()
                        aid, sid = admin.id, source.id
                        page = seed_legacy_archive_page(db, aid, sid, locator="1", position=1,
                                                        stream=BytesIO(original), public=True)
                        pid=page.id
                        db.commit()
                    env = {**os.environ, "PGPASSWORD": str(config.DB_PASSWORD)}
                    dump = subprocess.run(_pg_args("pg_dump","--format=c","--no-owner","--no-acl",name),
                                          env=env,capture_output=True,check=True,timeout=120).stdout
                    self.assertGreater(len(dump),100)
                    subprocess.run(_pg_args("pg_restore","--exit-on-error","--no-owner","--no-acl","--dbname",restored),
                                   env=env,input=dump,capture_output=True,check=True,timeout=120)
                finally:
                    target.dispose()
            with patch.object(config,"DB_NAME",restored):
                clone=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(cfg,"head")
                    command.check(cfg)
                    with Session(clone) as db:
                        page=db.get(ArchivePage,pid)
                        self.assertEqual((original,sha256(original).hexdigest(),True,None,None),
                                         (page.scan_data,page.sha256,page.is_public,page.djvu_sha256,page.djvu_page))
                    book=synthetic_djvu()
                    barrier=Barrier(2)
                    def upload(n):
                        with Session(clone) as db:
                            barrier.wait(timeout=10)
                            page=add_page(db,aid,sid,locator=str(n+1),position=n+1,
                                          stream=BytesIO(book),djvu_page=n)
                            result=page.id
                            db.commit()
                            return result
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        ids=list(pool.map(upload,(1,2)))
                    with Session(clone) as db:
                        self.assertEqual(1,db.query(ArchiveDjVuDocument).count())
                        rows=[db.get(ArchivePage,i) for i in ids]
                        self.assertEqual([1,2],[r.djvu_page for r in rows])
                        self.assertNotEqual(rows[0].sha256,rows[1].sha256)
                        self.assertEqual(book,djvu_original(db,sid,ids[0]))
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg,"a17_discussion")
                    with Session(clone) as db:
                        self.assertEqual(book,djvu_original(db,sid,ids[1]))
                    print(f"ARCHIVE_DJVU_PG legacy_backup_bytes={len(dump)} legacy_nullable=PASS duplicate_race=PASS downgrade_guard=PASS")
                finally:
                    clone.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                for dbname in (name,restored):
                    conn.execute(sa.text(f'DROP DATABASE "{dbname}" WITH (FORCE)'))
