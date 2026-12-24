"""A03.4: воспроизводимая лабораторная приёмка синтетического архива."""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from random import Random
import resource
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from PIL import Image
from sqlalchemy.orm import Session

from app import create_app
from components.models import (ArchiveClassification, ArchivePage, ArchivePageRevision,
                               Article, ArticleCitation, ResearchSource, User, UserActivity)
from database import engine
from services.archive_classification import save_classification, set_document_visibility
from services.archive_import import MAX_PAGES, MAX_TOTAL_BYTES, run
from services.archive_pages import change_page_visibility, page_links, replace_page_scan
from setting import config
from a025_acceptance_fixtures import _pg_args

# Только лабораторные базы. Не менять глобальные настройки PostgreSQL.
LOG_SETTINGS = {
    "log_statement": "none",
    "log_parameter_max_length": "0",
    "log_parameter_max_length_on_error": "0",
    "log_min_error_statement": "panic",
    "log_min_duration_statement": "-1",
    "log_error_verbosity": "terse",
}


@contextmanager
def isolated_database():
    name = "vrn_a0704_" + uuid4().hex
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for key, value in LOG_SETTINGS.items():
                conn.execute(sa.text(f'ALTER DATABASE "{name}" SET {key} = \'{value}\''))
        with patch.object(config, "DB_NAME", name):
            target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool,
                                      hide_parameters=True)
            try:
                yield name, target
            finally:
                target.dispose()
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'DROP DATABASE "{name}"'))


def synthetic_scan(index, large=False, near_limit=False):
    """Уникальные RGB-изображения с плохо сжимаемым содержимым, не архивные данные."""
    size = (1280, 960) if large else (640, 480)
    fmt = ("PNG" if index % 4 == 0 else "JPEG") if not large else "JPEG"
    if near_limit:
        size, fmt = (1600, 1200), "PNG"
    with Image.frombytes("RGB", size, Random(index).randbytes(size[0] * size[1] * 3)) as image:
        stream = BytesIO()
        image.save(stream, fmt, **({"quality": 90} if fmt == "JPEG" else {}))
    return stream.getvalue(), fmt.lower()


def measure(target, operation):
    queries = Counter()
    blob_reads = 0

    def observe(conn, cursor, statement, params, context, many):
        nonlocal blob_reads
        verb = statement.lstrip().split()[0].upper()
        queries[verb] += 1
        if verb == "SELECT" and "scan_data" in statement.lower():
            blob_reads += 1

    sa.event.listen(target, "before_cursor_execute", observe)
    tracemalloc.start()
    start = perf_counter()
    try:
        result = operation()
        return result, {"seconds": round(perf_counter() - start, 3),
                        "python_peak_bytes": tracemalloc.get_traced_memory()[1],
                        "rss_peak_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                        "sql": dict(queries), "blob_selects": blob_reads}
    finally:
        tracemalloc.stop()
        sa.event.remove(target, "before_cursor_execute", observe)


def snapshot(db):
    """Сверка метаданных и подлинных байтов по одной строке; не грузить весь архив."""
    result = {}
    for model in (ArchivePage, ArchivePageRevision, ArchiveClassification, ResearchSource,
                  Article, ArticleCitation, UserActivity):
        columns = list(model.__table__.columns)
        rows = db.execute(sa.select(*columns).order_by(*model.__table__.primary_key.columns)
                          .execution_options(yield_per=1))
        digest = sha256()
        count = size = 0
        for row in rows.mappings():
            values = dict(row)
            if "scan_data" in values:
                data = values.pop("scan_data")
                assert sha256(data).hexdigest() == values["sha256"]
                assert len(data) == values["byte_size"]
                size += len(data)
            digest.update(json.dumps(values, sort_keys=True, default=str, ensure_ascii=False).encode())
            count += 1
        result[model.__tablename__] = {"count": count, "bytes": size, "digest": digest.hexdigest()}
    return result


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL/Redis")
class ArchiveAcceptancePostgresTests(unittest.TestCase):
    def assert_read_only(self, metrics):
        self.assertFalse({"INSERT", "UPDATE", "DELETE"} & metrics["sql"].keys(), metrics)
        self.assertEqual(0, metrics["blob_selects"], metrics)

    def test_archive_import_public_pagination_and_full_restore(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertTrue(engine.hide_parameters)
        self.assertIn(config.DB_HOST, ("127.0.0.1", "localhost", "::1"))
        self.assertEqual("", config.INDEXNOW_KEY or "")
        with isolated_database() as (name, target), TemporaryDirectory(prefix="a0704-") as work:
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "head")
            command.check(cfg)
            root = Path(work)
            with Session(target) as db:
                for key, value in LOG_SETTINGS.items():
                    self.assertEqual(value, db.scalar(sa.text(f"SHOW {key}")))
                admin = User(username="archive-admin", email="archive-admin@example.test",
                             hash_password="fixture-disabled", user_data={"role": "admin"})
                source = ResearchSource(title="Лабораторный документ", source_type="archive",
                                        archive_code="Ф. 1 Оп. 2", fingerprint=uuid4().hex)
                private = ResearchSource(title="Отдельный синтетический документ", source_type="archive",
                                         fingerprint=uuid4().hex)
                article = Article(title="Лабораторная статья", slug="a0704-article",
                                  status="published", content="<p>Синтетическое свидетельство.</p>", author=admin)
                citation = ArticleCitation(source=source, article=article, pages="1")
                db.add_all([citation, private])
                db.commit()
                actor, source_id, standalone_id = admin.id, source.id, private.id
                original = snapshot(db)
                save_classification(db, actor, source_id, {"kind": "metric"}, expected_version=0)
                save_classification(db, actor, standalone_id, {"kind": "photo"}, expected_version=0)
                db.commit()
            report = {"batches": [], "sql_log_settings": LOG_SETTINGS, "seed": "deterministic RGB"}
            expected_hashes = {}
            start_position = 1

            def import_packet(size, src, first, large=False, near_limit=False):
                entries = []
                total = 0
                for pos in range(first, first + size):
                    data, ext = synthetic_scan(pos + (10000 if src == standalone_id else 0), large, near_limit)
                    filename = f"synthetic-{src}-{pos}.{ext}"
                    (root / filename).write_bytes(data)
                    digest = sha256(data).hexdigest()
                    entries.append({"file": filename, "position": pos, "locator": str(pos), "sha256": digest})
                    expected_hashes[(src, pos)] = digest
                    total += len(data)
                self.assertLessEqual(size, MAX_PAGES)
                self.assertLessEqual(total, MAX_TOTAL_BYTES)
                manifest = root / "manifest.json"
                manifest.write_text(json.dumps({"source_id": src, "pages": entries}))

                def execute(apply):
                    with Session(target) as db:
                        plan = run(db, actor_id=actor, manifest_path=manifest, apply=apply)
                        if apply:
                            db.commit()
                        else:
                            db.rollback()
                        return plan

                plan, preview = measure(target, lambda: execute(False))
                self.assertEqual((size, 0), (plan["new"], plan["created"]))
                self.assert_read_only(preview)
                self.assertLessEqual(preview["sql"].get("SELECT", 0), 4)
                applied, apply = measure(target, lambda: execute(True))
                self.assertEqual((size, size), (applied["new"], applied["created"]))
                repeated, repeat = measure(target, lambda: execute(True))
                self.assertEqual((0, size, 0), (repeated["new"], repeated["unchanged"], repeated["created"]))
                self.assert_read_only(repeat)
                self.assertLessEqual(repeat["sql"].get("SELECT", 0), 5)
                report["batches"].append({"pages": size, "input_bytes": total,
                                          "dry_run": preview, "apply": apply, "repeat": repeat})

            for size, large in ((1, False), (10, False), (30, False), (50, False), (10, True)):
                import_packet(size, source_id, start_position, large)
                start_position += size
            import_packet(5, source_id, start_position, near_limit=True)
            start_position += 5
            # 6 крупных файлов превышают суммарный предел; план отклонён без DML.
            manifest = root / "manifest.json"
            oversized = json.loads(manifest.read_text())
            last = oversized["pages"][-1]
            oversized["pages"].append(last | {"position": start_position, "locator": str(start_position)})
            self.assertGreater(sum((root / row["file"]).stat().st_size for row in oversized["pages"]), MAX_TOTAL_BYTES)
            manifest.write_text(json.dumps(oversized))
            def reject_oversized():
                with Session(target) as db:
                    with self.assertRaises(ValueError):
                        run(db, actor_id=actor, manifest_path=manifest)
                    db.rollback()
            _, rejected = measure(target, reject_oversized)
            self.assert_read_only(rejected)
            report["oversized_rejected"] = rejected
            import_packet(1, standalone_id, 1, True)
            with Session(target) as db:
                rows = db.execute(sa.select(ArchivePage.source_id, ArchivePage.position, ArchivePage.id,
                                            ArchivePage.sha256, ArchivePage.is_public)).all()
                self.assertEqual(expected_hashes, {(r.source_id, r.position): r.sha256 for r in rows})
                self.assertFalse(any(r.is_public for r in rows))
                ids = {(r.source_id, r.position): r.id for r in rows}
                self.assertEqual(107, len(ids))
                for pos in range(1, 41):
                    change_page_visibility(db, actor, source_id, ids[(source_id, pos)],
                                           public=True, expected_revision=1)
                set_document_visibility(db, actor, standalone_id, public=True, expected_version=1)
                change_page_visibility(db, actor, standalone_id, ids[(standalone_id, 1)],
                                       public=True, expected_revision=1)
                db.commit()
                links, link_metrics = measure(target, lambda: page_links(
                    db, [(source_id, str(p)) for p in range(1, start_position)]))
                self.assertEqual(40, len(links))
                self.assert_read_only(link_metrics)
                self.assertEqual(1, link_metrics["sql"].get("SELECT"))
                report["exact_links"] = link_metrics | {"candidates": start_position - 1, "matched": 40}
                self.assertEqual({}, page_links(db, [(source_id, "1–2"), (source_id, "Л. 1")]))
            app = create_app()
            app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True,
                              CACHE_KEY_PREFIX="a0704:" + uuid4().hex)
            base = app.config["PUBLIC_BASE_URL"]
            detail = f"/sources/{source_id}/"
            standalone = f"/sources/{standalone_id}/"
            first_id = ids[(source_id, 1)]
            original_hash = expected_hashes[(source_id, 1)]
            image = f"{detail}pages/{first_id}/image"
            standalone_image = f"{standalone}pages/{ids[(standalone_id, 1)]}/image"

            def check_routes(target, restored=False):
                with Session(target, expire_on_commit=False) as reader, patch(
                        "components.decorators.db.db_session", reader):
                    client = app.test_client()
                    def get(path):
                        return client.get(path, base_url=base)
                    for number in (1, 2):
                        response, metrics = measure(target, lambda: get(f"{detail}pages/?page={number}"))
                        self.assertEqual(200, response.status_code)
                        self.assert_read_only(metrics)
                        self.assertLessEqual(metrics["sql"].get("SELECT", 0), 10)
                        expected = range(1, 31) if number == 1 else range(31, 41)
                        for pos in expected:
                            self.assertIn(f"{detail}pages/{ids[(source_id, pos)]}/".encode(), response.data)
                        other_pos = 31 if number == 1 else 1
                        self.assertNotIn(f"{detail}pages/{ids[(source_id, other_pos)]}/".encode(), response.data)
                        self.assertLess(len(response.data), 200_000)
                        if not restored:
                            report[f"page_{number}"] = metrics | {"response_bytes": len(response.data)}
                    self.assertEqual(404, get(f"{detail}pages/?page=3").status_code)
                    self.assertEqual(404, get(f"{detail}pages/{ids[(source_id, 41)]}/image").status_code)
                    article_response = get("/article/a0704-article")
                    self.assertEqual(200, article_response.status_code)
                    self.assertIn(f"{detail}pages/{first_id}/".encode(), article_response.data)
                    response = get(image)
                    self.assertEqual(200, response.status_code)
                    self.assertEqual("private, no-store", response.headers["Cache-Control"])
                    self.assertEqual(expected_hashes[(source_id, 1)], sha256(response.data).hexdigest())
                    if restored:
                        self.assertEqual(404, get(standalone).status_code)
                        self.assertEqual(404, get(standalone_image).status_code)
                    else:
                        for _ in range(2):
                            self.assertEqual(200, get(standalone).status_code)
                            self.assertEqual(200, get(standalone_image).status_code)
                        reader.rollback()
                        replacement, _ = synthetic_scan(99999, True)
                        with Session(target) as writer:
                            replace_page_scan(writer, actor, source_id, first_id, expected_revision=1,
                                              reason="Лабораторная замена", stream=BytesIO(replacement))
                            writer.commit()
                        self.assertEqual(404, get(image).status_code)
                        reader.rollback()
                        with Session(target) as writer:
                            change_page_visibility(writer, actor, source_id, first_id,
                                                   public=True, expected_revision=2)
                            set_document_visibility(writer, actor, standalone_id, public=False,
                                                    expected_version=2)
                            writer.commit()
                        expected_hashes[(source_id, 1)] = sha256(replacement).hexdigest()
                        self.assertEqual(expected_hashes[(source_id, 1)], sha256(get(image).data).hexdigest())
                        self.assertEqual(404, get(standalone).status_code)
                        self.assertEqual(404, get(standalone_image).status_code)

            check_routes(target)
            with Session(target) as db:
                expected = snapshot(db)
                for table in ("articles", "article_citations", "research_sources"):
                    self.assertEqual(original[table], expected[table])
                self.assertEqual(1, expected["archive_page_revisions"]["count"])
                self.assertEqual(107, expected["archive_pages"]["count"])
                self.assertEqual(original_hash, db.get(ArchivePageRevision, (first_id, 1)).sha256)
                self.assertEqual(expected_hashes, {(r.source_id, r.position): r.sha256 for r in
                    db.execute(sa.select(ArchivePage.source_id, ArchivePage.position, ArchivePage.sha256))})
                self.assertEqual(107, db.query(UserActivity).filter_by(action="archive.page.create").count())
                report["storage"] = {
                    "current_bytes": expected["archive_pages"]["bytes"],
                    "history_bytes": expected["archive_page_revisions"]["bytes"],
                    "database_bytes": db.scalar(sa.text("SELECT pg_database_size(current_database())")),
                    "archive_relations_bytes": db.scalar(sa.text(
                        "SELECT pg_total_relation_size('archive_pages') + pg_total_relation_size('archive_page_revisions')"))}
                version = db.scalar(sa.text("SELECT version_num FROM alembic_version"))
            env = {**os.environ, "PGPASSWORD": str(config.DB_PASSWORD)}
            backup = root / "archive.dump"
            started = perf_counter()
            with backup.open("wb") as stream:
                subprocess.run(_pg_args("pg_dump", "--format=c", "--no-owner", "--no-acl", name),
                               env=env, stdout=stream, stderr=subprocess.PIPE, check=True, timeout=120)
            report["dump"] = {"bytes": backup.stat().st_size, "seconds": round(perf_counter()-started, 3)}
            with isolated_database() as (restored, clone):
                started = perf_counter()
                with backup.open("rb") as stream:
                    subprocess.run(_pg_args("pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                                            "--dbname", restored), env=env, stdin=stream,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=120)
                report["restore_seconds"] = round(perf_counter()-started, 3)
                with Session(clone) as db:
                    self.assertEqual(expected, snapshot(db))
                    self.assertEqual(version, db.scalar(sa.text("SELECT version_num FROM alembic_version")))
                app.config["CACHE_KEY_PREFIX"] += ":restored"
                check_routes(clone, restored=True)
            report["restored"] = {"current": 107, "history": 1, "hashes_and_metadata": True,
                                  "article_and_citation": True, "acl": True}
            print("A0704_PROFILE " + json.dumps(report, ensure_ascii=False), flush=True)
