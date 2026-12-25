"""Проверка паспорта, локальной готовности и отсутствия штамповки старых копий."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from scripts import server_update_backup as backup


def state(stamp="0"):
    return {
        "boot_id": "00000000-0000-0000-0000-000000000000",
        "units": {unit: stamp for unit in (
            "ks.service", "ks-celery.service", "ks-celery-beat.service"
        )},
    }


class ServerUpdateBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "copy"
        self.dest.mkdir()
        for name in backup.NAMES:
            (self.dest / name).write_bytes(b"synthetic")
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.data = {"version": 2, "database_identity": {"salt": "a"*64, "database": "b"*64,
                                     "configuration": "c"*64}, "source_commit": "a" * 40, "source_revision": "r1",
                     "created_at": self.now.strftime(backup.TIME),
                     "sha256": {name: backup.digest(self.dest / name) for name in backup.NAMES},
                     "service_state": state()}
        self.write()

    def write(self):
        (self.dest / backup.PASSPORT).write_text(json.dumps(self.data))

    def test_valid_passport_and_digest(self):
        data, identity = backup.validated_passport(self.dest, self.now)
        self.assertEqual(data, self.data)
        self.assertEqual(identity, backup.digest(self.dest / backup.PASSPORT))

    def test_old_or_future_passport(self):
        for when in (self.now - timedelta(hours=25), self.now + timedelta(minutes=2)):
            with self.subTest(when=when):
                self.data["created_at"] = when.strftime(backup.TIME)
                self.write()
                with self.assertRaises(backup.BackupError):
                    backup.validated_passport(self.dest, self.now)

    def test_malformed_or_duplicate_fields(self):
        path = self.dest / backup.PASSPORT
        path.write_text('{"version":1,"version":1}')
        with self.assertRaises(backup.BackupError):
            backup.validated_passport(self.dest, self.now)
        self.data["source_revision"] = "not a revision"
        self.write()
        with self.assertRaises(backup.BackupError):
            backup.validated_passport(self.dest, self.now)

    def test_backup_hash_changed_and_symlink_refused(self):
        file = self.dest / "database.dump"
        file.write_bytes(b"changed")
        with self.assertRaises(backup.BackupError):
            backup.validated_passport(self.dest, self.now)
        file.unlink()
        other = self.dest.parent / "other"
        other.write_bytes(b"synthetic")
        file.symlink_to(other)
        with self.assertRaises(backup.BackupError):
            backup.validated_passport(self.dest, self.now)

    def test_service_transition_refused_except_explicit_resume(self):
        with patch.object(backup, "services_stopped", return_value=state()), \
                patch.object(backup, "verify_database", return_value="r1"):
            self.assertEqual(backup.verify_for_update(self.dest, "ks", None)[0], self.data)
        with patch.object(backup, "services_stopped", return_value=state("123")), \
                patch.object(backup, "verify_database", return_value="r1"):
            with self.assertRaises(backup.BackupError):
                backup.verify_for_update(self.dest, "ks", None)
            self.assertEqual(backup.verify_for_update(self.dest, "ks", None, resume=True)[0], self.data)

    def test_stopped_state_checked_on_each_service(self):
        def show(args, **kwargs):
            return "inactive\n" if "ActiveState" in args[2] else "123\n"
        with patch.object(backup.subprocess, "check_output", side_effect=show), \
                patch.object(Path, "read_text", return_value=state()["boot_id"]):
            self.assertEqual(backup.services_stopped("ks"), state("123"))
        with patch.object(backup.subprocess, "check_output", return_value="active"):
            with self.assertRaises(backup.BackupError):
                backup.services_stopped("ks")

    def test_never_stamps_existing_directory(self):
        project = self.dest.parent / "project"
        project.mkdir()
        (project / ".env").write_text("SYNTHETIC")
        previews, avatars = project / "previews", project / "avatars"
        previews.mkdir()
        avatars.mkdir()
        config = SimpleNamespace(UPLOAD_FOLDER=previews, AVATARS_FOLDER=avatars)
        before = (self.dest / backup.PASSPORT).read_bytes()
        with patch.object(backup, "git_sha", return_value="b" * 40), \
                patch.object(backup, "revision", return_value="r2"), \
                patch.object(backup.subprocess, "run") as command:
            with self.assertRaises(FileExistsError):
                backup.create_backup(project, self.dest, config, state)
            command.assert_not_called()
        self.assertEqual((self.dest / backup.PASSPORT).read_bytes(), before)

    def test_symlink_destination_and_media_refused(self):
        project = self.dest.parent / "project"
        project.mkdir()
        (project / ".env").write_text("SYNTHETIC")
        previews, avatars = project / "previews", project / "avatars"
        previews.mkdir()
        avatars.mkdir()
        config = SimpleNamespace(UPLOAD_FOLDER=previews, AVATARS_FOLDER=avatars)
        dest = self.dest.parent / "linked"
        dest.symlink_to(self.dest.parent / "other")
        with self.assertRaises(backup.BackupError):
            backup.create_backup(project, dest, config, state)
        (previews / "outside").symlink_to(self.dest / "database.dump")
        with self.assertRaises(backup.BackupError):
            backup.create_backup(project, self.dest.parent / "new", config, state)

    def test_postgres_client_major_matches_source_not_just_newer(self):
        with patch.object(backup, "server_major", return_value=16), \
                patch.object(backup, "connection"), patch.object(backup, "database_identity"), \
                patch.object(backup.subprocess, "check_output", return_value="pg_dump (PostgreSQL) 18.7"):
            with self.assertRaisesRegex(backup.BackupError, "PostgreSQL 16"):
                backup.require_pg_clients(None)
        with patch.object(backup, "server_major", return_value=16), \
                patch.object(backup, "connection"), patch.object(backup, "database_identity"), \
                patch.object(backup.subprocess, "check_output",
                             side_effect=["pg_dump (PostgreSQL) 16.1", "pg_restore (PostgreSQL) 16.2"]):
            backup.require_pg_clients(None)

    def test_legacy_or_malformed_database_identity_refused(self):
        for change in ({"version": 1}, {"database_identity": {}},
                       {"database_identity": {"salt": "bad", "database": "b"*64,
                                              "configuration": "c"*64}}):
            with self.subTest(change=change):
                before = self.data.copy()
                self.data.update(change)
                self.write()
                with self.assertRaises(backup.BackupError):
                    backup.validated_passport(self.dest, self.now)
                self.data = before

    def test_different_database_and_configuration_fail_closed(self):
        expected = self.data["database_identity"]
        for field in ("database", "configuration"):
            with patch.object(backup, "connection"), \
                    patch.object(backup, "database_identity", return_value={**expected, field: "d"*64}):
                with self.assertRaisesRegex(backup.BackupError, "отличаются"):
                    backup.verify_database(None, expected)

    def test_readiness_uses_only_loopback_and_canonical_host(self):
        config = SimpleNamespace(PUBLIC_BASE_URL="https://example.invalid")
        with patch.object(backup.http.client, "HTTPConnection") as connect:
            response = MagicMock(status=200)
            response.getheader.return_value = "text/html; charset=utf-8"
            response.read.return_value = b"<"
            connect.return_value.getresponse.return_value = response
            backup.check_ready(config, 8123)
            connect.assert_called_once_with("127.0.0.1", 8123, timeout=3)
            connect.return_value.request.assert_called_once_with(
                "GET", "/", headers={"Host": "example.invalid", "Connection": "close"})

    def test_readiness_refuses_redirect_and_retries_bounded(self):
        config = SimpleNamespace(PUBLIC_BASE_URL="https://example.invalid")
        with patch.object(backup.http.client, "HTTPConnection") as connect, \
                patch.object(backup.time, "sleep") as sleep:
            connect.return_value.getresponse.return_value.status = 301
            with self.assertRaises(backup.BackupError):
                backup.check_ready(config, 8000)
            self.assertEqual(connect.call_count, 10)
            self.assertEqual(sleep.call_count, 9)
