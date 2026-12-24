"""Реальная лабораторная копия/восстановление и частичная миграция."""
from contextlib import contextmanager
import re
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from copy import copy
import unittest
from uuid import uuid4
from unittest.mock import patch

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from database import engine
from scripts import server_update_backup as backup
from setting import config
from test_server_update_backup import state


@contextmanager
def matching_clients(root):
    """В CI берём точный клиент из уже запущенного service container.

    Runner может иметь только PostgreSQL 18; контейнер с сервером16 содержит
    клиент16. Wrapper лишь передаёт аргументы и байты custom dump через stdin/
    stdout. Локально используются установленные matching native tools.
    """
    container = os.getenv("A025_POSTGRES_CONTAINER")
    if not container:
        yield
        return
    if not re.fullmatch(r"[a-fA-F0-9]{12,64}", container):
        raise RuntimeError("Некорректный ID изолированного PostgreSQL service container")
    binaries = root / "pg-clients"
    binaries.mkdir(mode=0o700)
    for program in ("pg_dump", "pg_restore"):
        script = binaries / program
        # Не монтируем каталоги и не создаём контейнеры, используем штатный
        # service. Секрет синтетической CI БД передаётся только через env.
        script.write_text(
            "#!/bin/bash\nset -euo pipefail\n"
            f"program={program}\ncontainer={container}\n"
            'args=("$@")\n'
            'if [[ "$program" == pg_restore && $# -gt 0 && -f "${!#}" ]]; then\n'
            '  file="${!#}"\n  args=("${@:1:$(($#-1))}")\n'
            '  exec docker exec -i -e PGHOST=127.0.0.1 -e PGPORT=5432 '
            '-e PGDATABASE -e PGUSER -e PGPASSWORD "$container" "$program" "${args[@]}" < "$file"\n'
            'fi\n'
            'exec docker exec -i -e PGHOST=127.0.0.1 -e PGPORT=5432 '
            '-e PGDATABASE -e PGUSER -e PGPASSWORD "$container" "$program" "${args[@]}"\n'
        )
        script.chmod(0o700)
        subprocess.run(["bash", "-n", str(script)], check=True)
    with patch.dict(os.environ, {"PATH": str(binaries) + os.pathsep + os.environ["PATH"]}):
        yield


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class ServerUpdateBackupPostgresTests(unittest.TestCase):
    def test_dump_restore_and_retry_after_committed_partial_migration(self):
        # Не использовать реальную базу сайта: только уникальные временные БД
        # на том же изолированном лабораторном сервере, что и прежние тесты.
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        self.assertIn(config.DB_HOST, {"localhost", "127.0.0.1", "::1"})
        names = ["vrn_updater_" + uuid4().hex for _ in range(2)]
        for name in names:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
            self.addCleanup(self.drop_database, name)
        source, restored = [
            sa.create_engine(sa.URL.create("postgresql", username=config.DB_USER,
                                           password=config.DB_PASSWORD, host=config.DB_HOST,
                                           port=int(config.DB_PORT), database=name),
                             poolclass=sa.pool.NullPool) for name in names
        ]
        self.addCleanup(source.dispose)
        self.addCleanup(restored.dispose)

        with tempfile.TemporaryDirectory(prefix="updater-backup-lab-") as directory, \
                matching_clients(Path(directory)):
            root = Path(directory)
            project = root / "checkout"
            project.mkdir()
            (project / ".env").write_text("SYNTHETIC=never-in-passport\n")
            previews, avatars = project / "previews", project / "avatars"
            previews.mkdir()
            avatars.mkdir()
            (previews / "image.bin").write_bytes(b"synthetic preview")
            (avatars / "avatar.bin").write_bytes(b"synthetic avatar")
            subprocess.run(["git", "init", "-q", "-b", "master", str(project)], check=True)
            subprocess.run(["git", "-C", str(project), "add", "."], check=True)
            subprocess.run(["git", "-C", str(project), "-c", "user.name=Synthetic",
                            "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "Synthetic"],
                           check=True)

            migrations = root / "migrations"
            versions = migrations / "versions"
            versions.mkdir(parents=True)
            (migrations / "env.py").write_text(
                'from alembic import context\n'
                'connection = context.config.attributes["connection"]\n'
                'context.configure(connection=connection, transaction_per_migration=True)\n'
                'with context.begin_transaction():\n'
                '    context.run_migrations()\n'
            )
            for rev, down, body in [
                ("r1", None, '    op.execute("CREATE TABLE sample (name text primary key)")\n'),
                ("r2", "r1", '    op.execute("INSERT INTO sample VALUES (\'r2 committed\')")\n'),
                ("r3", "r2", '    op.execute("INSERT INTO sample VALUES (\'r3 committed\')")\n'
                             '    if context.config.attributes.get("fail_r3"):\n'
                             '        raise RuntimeError("synthetic failure")\n'),
            ]:
                (versions / f"{rev}.py").write_text(
                    "from alembic import op, context\n"
                    + f"revision = {rev!r}\ndown_revision = {down!r}\n"
                    + "branch_labels = None\ndepends_on = None\ndef upgrade():\n"
                    + body + "def downgrade():\n    raise RuntimeError('no downgrade')\n")
            cfg = Config()
            cfg.set_main_option("script_location", str(migrations))

            def upgrade(target, fail=False):
                with source.connect() as conn:
                    cfg.attributes["connection"] = conn
                    cfg.attributes["fail_r3"] = fail
                    command.upgrade(cfg, target)

            upgrade("r1")
            with source.begin() as conn:
                conn.execute(sa.text("INSERT INTO sample VALUES ('source data')"))

            db_config = copy(config)
            db_config.DB_NAME = names[0]
            db_config.UPLOAD_FOLDER = previews
            db_config.AVATARS_FOLDER = avatars
            dest = root / "new-copy"
            manifest = backup.create_backup(project, dest, db_config, state)
            before = {name: backup.digest(dest / name) for name in (*backup.NAMES, backup.PASSPORT)}
            self.assertEqual(manifest["source_revision"], "r1")
            self.assertEqual(manifest["source_commit"], backup.git_sha(project))
            self.assertEqual(dest.stat().st_mode & 0o077, 0)
            self.assertTrue(all((dest / name).stat().st_mode & 0o077 == 0 for name in before))
            self.assertNotIn("never-in-passport", (dest / backup.PASSPORT).read_text())
            self.assertEqual(backup.validated_passport(dest)[0], manifest)
            self.assertEqual(backup.verify_database(db_config, manifest["database_identity"]), "r1")
            # Тот же кластер и та же ревизия, но другая БД (импортируется
            # копия ниже). Подмена имени приводит к отказу даже при совпадающей схеме.
            alias = copy(db_config)
            alias.DB_HOST = "localhost" if db_config.DB_HOST != "localhost" else "127.0.0.1"
            self.assertEqual(backup.revision(alias), "r1")
            with backup.connection(alias) as db:
                alias_identity = backup.database_identity(db, alias, manifest["database_identity"]["salt"])
            self.assertEqual(alias_identity["database"], manifest["database_identity"]["database"])
            self.assertNotEqual(alias_identity["configuration"], manifest["database_identity"]["configuration"])
            with self.assertRaisesRegex(backup.BackupError, "отличаются"):
                backup.verify_database(alias, manifest["database_identity"])
            for value in (db_config.DB_PASSWORD, db_config.DB_NAME, db_config.DB_USER):
                self.assertNotIn(value, (dest / backup.PASSPORT).read_text())

            with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
                upgrade("head", fail=True)
            # r2 действительно закоммичена, r3 откатилась транзакционно.
            self.assertEqual(backup.revision(db_config), "r2")
            self.assertEqual(backup.verify_database(db_config, manifest["database_identity"]), "r2")
            with source.connect() as conn:
                self.assertEqual(conn.execute(sa.text("SELECT name FROM sample ORDER BY name")).scalars().all(),
                                 ["r2 committed", "source data"])
            self.assertEqual(backup.validated_passport(dest)[0]["source_revision"], "r1")
            upgrade("head")
            self.assertEqual(backup.revision(db_config), "r3")
            with source.connect() as conn:
                self.assertEqual(conn.execute(sa.text("SELECT name FROM sample ORDER BY name")).scalars().all(),
                                 ["r2 committed", "r3 committed", "source data"])

            restored_config = copy(db_config)
            restored_config.DB_NAME = names[1]
            subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                            "--dbname", names[1], str(dest / "database.dump")],
                           env=backup.pg_env(restored_config), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=60)
            self.assertEqual(backup.revision(restored_config), "r1")
            with backup.connection(restored_config) as db:
                restored_identity = backup.database_identity(db, restored_config, manifest["database_identity"]["salt"])
            self.assertNotEqual(restored_identity["database"], manifest["database_identity"]["database"])
            with self.assertRaisesRegex(backup.BackupError, "отличаются"):
                backup.verify_database(restored_config, manifest["database_identity"])
            with restored.connect() as conn:
                self.assertEqual(conn.execute(sa.text("SELECT name FROM sample")).scalars().all(),
                                 ["source data"])
            with tarfile.open(dest / "files.tar.gz", "r:gz") as archive:
                self.assertEqual(archive.extractfile(".env").read(), b"SYNTHETIC=never-in-passport\n")
                self.assertEqual(archive.extractfile("previews/image.bin").read(), b"synthetic preview")
                self.assertEqual(archive.extractfile("avatars/avatar.bin").read(), b"synthetic avatar")
            self.assertEqual({name: backup.digest(dest / name) for name in before}, before)

    @staticmethod
    def drop_database(name):
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'DROP DATABASE "{name}"'))
