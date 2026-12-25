"""Проверки update.sh: только локальный Git и имитация systemd/Python/копии."""
import os
import hashlib
import json
import signal
import sys
import time
from datetime import datetime, timezone
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "update.sh"
HELPER = SCRIPT.parent / "scripts/server_update_backup.py"


class UpdateScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="update-test-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "project"
        self.repo.mkdir()
        self.remote = self.base / "remote.git"
        self.publisher = self.base / "publisher"
        self.fake = self.base / "bin"
        self.fake.mkdir()
        self.calls = self.base / "calls"
        self.state = self.base / "state"
        self.state.mkdir()
        self.backup = self.base / "backup"
        self.backup.mkdir()
        (self.backup / "database.dump").write_text("synthetic")
        (self.backup / "files.tar.gz").write_text("synthetic")
        self.env = dict(os.environ, HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL="/dev/null", TEST_ROOT=str(self.repo),
                        TEST_CALLS=str(self.calls), TEST_STATE=str(self.state),
                        PATH=str(self.fake) + os.pathsep + os.environ["PATH"])
        self.git("init", "--bare", str(self.remote), cwd=self.base)
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Synthetic")
        self.git("config", "user.email", "synthetic@example.invalid")
        self.write(self.repo / "update.sh", SCRIPT.read_text(), executable=True)
        self.write(self.repo / "scripts/server_update_backup.py", HELPER.read_text())
        self.write(self.repo / ".gitignore", "logs/\nnvenv/\n.env\n")
        self.write(self.repo / "requirements.txt", "")
        self.write(self.repo / "setting.py", "# synthetic")
        self.write(self.repo / "alembic.ini", "# synthetic")
        self.write(self.repo / "revision", "old")
        self.write(self.repo / ".env", "SYNTHETIC_ONLY=true\n")
        self.git("add", ".")
        self.git("commit", "-m", "Initial")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "master")
        self.old = self.git("rev-parse", "HEAD").strip()
        self.passport = {
            "version": 2, "database_identity": {"salt": "a"*64, "database": "b"*64,
                                         "configuration": "c"*64}, "source_commit": self.old, "source_revision": "r1",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sha256": {name: hashlib.sha256((self.backup / name).read_bytes()).hexdigest()
                       for name in ("database.dump", "files.tar.gz")},
            "service_state": {"boot_id": "00000000-0000-0000-0000-000000000000",
                              "units": {unit: "0" for unit in ("ks.service", "ks-celery.service",
                                                              "ks-celery-beat.service")}},
        }
        self.write(self.backup / "backup.json", json.dumps(self.passport))
        self.write(self.base / "db-revision", "r1")
        self.git("clone", str(self.remote), str(self.publisher), cwd=self.base)
        self.git("checkout", "master", cwd=self.publisher)
        self.git("config", "user.name", "Synthetic", cwd=self.publisher)
        self.git("config", "user.email", "synthetic@example.invalid", cwd=self.publisher)
        self.write(self.publisher / "revision", "new")
        self.write(self.publisher / "new-source.py", "# source")
        self.git("add", "revision", "new-source.py", cwd=self.publisher)
        self.git("commit", "-m", "Release", cwd=self.publisher)
        self.git("push", "origin", "master", cwd=self.publisher)
        self.target = self.git("rev-parse", "HEAD", cwd=self.publisher).strip()
        self.write(self.repo / "nvenv/pyvenv.cfg", "synthetic")
        (self.repo / "nvenv/lib/site-packages").mkdir(parents=True)
        self.write(self.repo / "nvenv/bin/python", """#!/bin/bash
base=$(dirname "$(dirname "$(dirname "$0")")")
data=$(dirname "$base")
if [[ "$1" == -c ]]; then
  if [[ "$2" == *DejaVuSans* && -e "$data/missing-font" ]]; then exit 1; fi
  [[ "$2" != *sysconfig* ]] || echo "$base/nvenv/lib/site-packages"
  exit 0
fi
if [[ "$*" == '-m pip --version' ]]; then exit 0; fi
if [[ "$1" == -B ]]; then
  case "$3" in
    revision) cat "$data/db-revision"; exit 0 ;;
    clients) [[ ! -e "$data/wrong-pg-major" ]] || exit 5; exit 0 ;;
    verify)
      [[ ! -e "$data/wrong-identity" ]] || exit 5
      exec @REAL_PYTHON@ -B -c 'import runpy,sys,pathlib; m=runpy.run_path(sys.argv[1]); d,i=m["validated_passport"](pathlib.Path(sys.argv[2])); print(d["source_commit"],d["source_revision"],i,pathlib.Path(sys.argv[3]).read_text().strip())' "$2" "$5" "$data/db-revision"
      ;;
    database)
      [[ ! -e "$data/wrong-identity-after-merge" ]] || exit 5
      exit 0
      ;;
    ready)
      echo "ready $5" >> "$data/calls"
      [[ ! -e "$data/fail-ready" ]] || exit 4
      exit 0 ;;
    create) echo 'create backup' >> "$data/calls"; exit 0 ;;
  esac
fi
printf '%s\n' "$*" >> "$data/calls"
if [[ "$*" == '-m pip install '* && -e "$data/fail-pip" ]]; then exit 8; fi
if [[ "$*" == '-m alembic upgrade head' ]]; then
  if [[ -e "$data/interrupt-migration" ]]; then
    touch "$data/migration-started"
    sleep 30
  fi
  if [[ -e "$data/fail-migration" ]]; then
    echo r2_partial > "$data/db-revision"
    echo 'synthetic migration failure password=never-log-me' >&2
    exit 7
  fi
  echo r3 > "$data/db-revision"
fi
echo "synthetic $*"
""".replace("@REAL_PYTHON@", sys.executable), executable=True)
        self.write(self.fake / "id", """#!/bin/bash
if [[ -e "$TEST_ROOT/../as-root" ]]; then
  [[ "$1" == -u ]] && echo 0 || echo root
elif [[ -e "$TEST_ROOT/../other-user" ]]; then
  [[ "$1" == -u ]] && echo 1000 || echo nobody
else
  exec /usr/bin/id "$@"
fi
""", executable=True)
        self.write(self.fake / "runuser", """#!/bin/bash
[[ "$1 $2 $3" == '-u www-data --' ]] || exit 90
shift 3
if [[ "$*" == *' -m pip '* || "$*" == *' -m alembic '* ]]; then
  echo "runuser www-data $*" >> "$TEST_CALLS"
fi
exec "$@"
""", executable=True)
        self.write(self.fake / "sudo", """#!/bin/bash
[[ ! -e "$TEST_ROOT/../no-sudo" ]] || exit 90
[[ "$1" == -n ]] && shift
exec "$@"
""", executable=True)
        self.write(self.fake / "systemctl", """#!/bin/bash
set -eu
case "$1" in
 show)
    property=${2#--property=}; unit=$4
    case "$property" in
      LoadState) echo loaded ;;
      WorkingDirectory) echo "$TEST_ROOT" ;;
      ExecStart)
        env=nvenv
        [[ ! -e "$TEST_ROOT/../wrong-venv" ]] || env=venv
        echo "{ path=$TEST_ROOT/$env/bin/python ; argv[]=python ; }" ;;
      EnvironmentFiles) echo "$TEST_ROOT/.env (ignore_errors=no)" ;;
      Environment) [[ ! -e "$TEST_ROOT/../wrong-db" ]] || echo "DB_USER=hidden"; exit 0 ;;
      User) if [[ -e "$TEST_ROOT/../as-root" || -e "$TEST_ROOT/../other-user" ]]; then echo www-data; else id -un; fi ;;
      ActiveState) cat "$TEST_STATE/$unit" 2>/dev/null || echo inactive ;;
      *) exit 3 ;;
    esac ;;
 stop|start)
    echo "$1 $2" >> "$TEST_CALLS"
    if [[ $1 == stop ]]; then
      [[ ! -e "$TEST_ROOT/../fail-stop" || "$2" != ks-celery.service ]] || exit 6
      echo inactive > "$TEST_STATE/$2"; else
      [[ ! -e "$TEST_ROOT/../fail-start" || "$2" != ks-celery.service ]] || exit 9
      echo active > "$TEST_STATE/$2"
    fi ;;
 is-active) [[ $(cat "$TEST_STATE/$3" 2>/dev/null || echo inactive) == active ]] ;;
 *) exit 3 ;;
esac
""", executable=True)
        self.write(self.fake / "tee", """#!/bin/bash
data=$(cat)
if [[ -e "$TEST_ROOT/../fail-log" && "$data" == 'synthetic -m pip install'* ]]; then
  echo 'synthetic log failure' >&2
  exit 11
fi
printf '%s\n' "$data" | /usr/bin/tee "$@"
""", executable=True)
        for name in ("pg_restore", "tar"):
            self.write(self.fake / name, "#!/bin/bash\nexit 0\n", executable=True)

    @staticmethod
    def write(path, value, executable=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        if executable:
            path.chmod(0o700)

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo,
                                       env=self.env, stderr=subprocess.STDOUT,
                                       text=True)

    def run_script(self, *args):
        return subprocess.run(["bash", "update.sh", *args], cwd=self.repo, env=self.env,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=20)

    def run_update(self, *args):
        return self.run_script("--backup-dir", str(self.backup),
                               "--expected-commit", self.target, *args)

    def logged_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assert_no_start(self):
        self.assertFalse(any(line.startswith("start ") for line in self.logged_calls()))

    def test_success_order_and_private_log(self):
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.logged_calls(), [
            "stop ks-celery-beat.service", "stop ks-celery.service", "stop ks.service",
            "-m pip install --disable-pip-version-check -r requirements.txt",
            "-m pip check", "-m alembic upgrade head", "-m alembic current",
            "start ks.service", "ready 8000", "start ks-celery.service", "start ks-celery-beat.service",
        ])
        log = self.repo / "logs/update.log"
        self.assertIn("УСПЕХ:", log.read_text())
        self.assertEqual(log.stat().st_mode & 0o077, 0)
        self.assertTrue((self.repo / "new-source.py").stat().st_mode & 0o004)

    def test_migration_failure_does_not_start_and_masks_password(self):
        (self.base / "fail-migration").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 7, result.stdout)
        self.assert_no_start()
        logged = (self.repo / "logs/update.log").read_text()
        self.assertIn("synthetic migration failure", logged)
        self.assertIn("ОБНОВЛЕНИЕ ПРЕРВАНО", logged)
        self.assertNotIn("never-log-me", logged)
        self.assertNotIn("never-log-me", result.stdout)

    def test_corrected_migration_retry_preserves_backup_and_target(self):
        dump = self.backup / "database.dump"
        files = self.backup / "files.tar.gz"
        before = (dump.read_bytes(), files.read_bytes())
        failure = self.base / "fail-migration"
        failure.touch()
        first = self.run_update()
        self.assertEqual(first.returncode, 7, first.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.target)
        self.assert_no_start()
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "inactive")
        self.assertEqual((dump.read_bytes(), files.read_bytes()), before)
        self.assertEqual((self.repo / "logs/update.resume").stat().st_mode & 0o077, 0)
        count = len(self.logged_calls())

        # Исправили искусственную причину отказа; службы и backup не менялись.
        # Повторный запуск использует тот же проверенный SHA, не делает reset
        # или downgrade, не перезаписывает копию.
        failure.unlink()
        self.assertEqual((self.base / "db-revision").read_text().strip(), "r2_partial")
        refused = self.run_update()
        self.assertNotEqual(refused.returncode, 0)
        wrong_rev = self.run_update("--resume", "--expected-revision", "r1")
        self.assertNotEqual(wrong_rev.returncode, 0)
        # Новая версия опубликована во время остановки, но не меняет запись resume.
        self.write(self.publisher / "revision", "newer")
        self.git("add", "revision", cwd=self.publisher)
        self.git("commit", "-m", "Later release", cwd=self.publisher)
        self.git("push", "origin", "master", cwd=self.publisher)
        newer = self.git("rev-parse", "HEAD", cwd=self.publisher).strip()
        self.assertNotEqual(self.target, newer)
        wrong_target = self.run_script("--backup-dir", str(self.backup), "--expected-commit",
                                       newer, "--resume", "--expected-revision", "r2_partial")
        self.assertNotEqual(wrong_target.returncode, 0)
        second = self.run_update("--resume", "--expected-revision", "r2_partial")
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.logged_calls()[count:], [
            "stop ks-celery-beat.service", "stop ks-celery.service", "stop ks.service",
            "-m pip install --disable-pip-version-check -r requirements.txt",
            "-m pip check", "-m alembic upgrade head", "-m alembic current",
            "start ks.service", "ready 8000", "start ks-celery.service", "start ks-celery-beat.service",
        ])
        self.assertEqual((dump.read_bytes(), files.read_bytes()), before)
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "active")

    def test_database_identity_changed_before_update(self):
        (self.base / "wrong-identity").touch()
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("идентичность базы PostgreSQL", result.stdout)
        self.assertEqual(self.logged_calls(), [])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.old)

    def test_database_identity_changed_after_checkout_before_migration(self):
        (self.base / "wrong-identity-after-merge").touch()
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.target)
        self.assertNotIn("-m alembic upgrade head", self.logged_calls())
        self.assert_no_start()
        self.assertTrue((self.repo / "logs/update.resume").is_file())

    def test_start_failure_stops_partially_started_services(self):
        (self.base / "fail-start").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 9, result.stdout)
        self.assertEqual(self.logged_calls()[-3:], [
            "stop ks-celery-beat.service", "stop ks-celery.service", "stop ks.service"])
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "inactive")

    def test_check_does_not_change_tracked_checkout_or_touch_services(self):
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.old)
        self.assert_no_start()
        self.assertEqual(self.logged_calls(), [])

    def test_divergence_refused_before_service_changes(self):
        self.write(self.repo / "local", "local")
        self.git("add", "local")
        self.git("commit", "-m", "Local")
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("расходится", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_dirty_checkout_refused(self):
        self.write(self.repo / "revision", "local change")
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("незакоммиченные", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_wrong_expected_sha_refused(self):
        result = self.run_script("--backup-dir", str(self.backup),
                                 "--expected-commit", self.old)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ожидаемым SHA", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_missing_backup_archive_refused(self):
        (self.backup / "files.tar.gz").unlink()
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("резервной копии", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_wrong_service_venv_refused(self):
        (self.base / "wrong-venv").touch()
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ExecStart", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_wrong_service_db_refused(self):
        (self.base / "wrong-db").touch()
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DB_*", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_missing_backup_refused(self):
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--backup-dir", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_running_service_requires_consistent_backup(self):
        self.write(self.state / "ks.service", "active")
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("согласованной резервной копии", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_expected_commit_is_required(self):
        result = self.run_script("--backup-dir", str(self.backup))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_check_without_sudo(self):
        (self.base / "no-sudo").touch()
        self.assertEqual(self.run_script("--check").returncode, 0)
        self.assertEqual(self.logged_calls(), [])

    def test_wrong_postgres_client_refused_before_update(self):
        (self.base / "wrong-pg-major").touch()
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 5, result.stdout)
        result = self.run_update()
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_missing_pdf_fonts_refuse_before_stop(self):
        (self.base / "missing-font").touch()
        result = self.run_script("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fonts-dejavu-core fonts-dejavu-extra", result.stdout)
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fonts-dejavu-core fonts-dejavu-extra", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_check_other_user_is_read_only_without_sudo(self):
        (self.base / "other-user").touch()
        (self.base / "no-sudo").touch()
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("права другого пользователя", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_refuses_wrong_source_revision(self):
        self.passport["source_revision"] = "wrong_revision"
        self.write(self.backup / "backup.json", json.dumps(self.passport))
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ревизии Alembic", result.stdout)
        self.assertEqual(self.logged_calls(), [])

    def test_refuses_changed_or_wrong_source_passport_before_mutation(self):
        (self.backup / "database.dump").write_text("different")
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.old)
        self.assertEqual(self.logged_calls(), [])
        (self.backup / "database.dump").write_text("synthetic")
        self.passport["source_commit"] = self.target
        self.write(self.backup / "backup.json", json.dumps(self.passport))
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.logged_calls(), [])

    def test_resume_refuses_altered_passport(self):
        (self.base / "fail-migration").touch()
        self.assertEqual(self.run_update().returncode, 7)
        count = len(self.logged_calls())
        (self.base / "fail-migration").unlink()
        self.write(self.backup / "backup.json", json.dumps(self.passport, indent=2))
        result = self.run_update("--resume", "--expected-revision", "r2_partial")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.logged_calls()), count)
        self.assert_no_start()

    def test_dependency_failure_no_migration(self):
        (self.base / "fail-pip").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 8, result.stdout)
        self.assertNotIn("-m alembic upgrade head", self.logged_calls())
        self.assert_no_start()

    def test_log_failure_stops_next_step_and_preserves_command_status(self):
        (self.base / "fail-log").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 11, result.stdout)
        self.assertIn("команда=0", result.stdout)
        self.assertIn("журнал=11", result.stdout)
        self.assertNotIn("-m alembic upgrade head", self.logged_calls())
        self.assert_no_start()

    def test_stop_failure_before_checkout_and_dependencies(self):
        (self.base / "fail-stop").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 6, result.stdout)
        self.assertEqual(self.logged_calls(), ["stop ks-celery-beat.service", "stop ks-celery.service"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.old)
        self.assertFalse((self.repo / "logs/update.resume").exists())

    def test_readiness_failure_stops_web_and_never_starts_workers(self):
        (self.base / "fail-ready").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertIn("start ks.service", self.logged_calls())
        self.assertNotIn("start ks-celery.service", self.logged_calls())
        self.assertNotIn("start ks-celery-beat.service", self.logged_calls())
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "inactive")

    def test_runuser_pip_and_alembic_same_runtime(self):
        (self.base / "as-root").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout)
        runuser = [call for call in self.logged_calls() if call.startswith("runuser www-data ")]
        self.assertEqual(len(runuser), 4)
        self.assertTrue(all("env -i" in call and "nvenv/bin/python" in call for call in runuser))
        self.assertTrue(any("-m pip install" in call for call in runuser))
        self.assertTrue(any("-m pip check" in call for call in runuser))
        self.assertTrue(any("-m alembic upgrade head" in call for call in runuser))
        self.assertTrue(any("-m alembic current" in call for call in runuser))

    def test_incoming_untracked_path_collision(self):
        path = "new\nfile"
        self.write(self.publisher / path, "release content")
        self.git("add", path, cwd=self.publisher)
        self.git("commit", "-m", "Another file", cwd=self.publisher)
        self.git("push", "origin", "master", cwd=self.publisher)
        self.target = self.git("rev-parse", "HEAD", cwd=self.publisher).strip()
        self.write(self.repo / path, "local only")
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("неотслеживаемыми", result.stdout)
        self.assertEqual((self.repo / path).read_text(), "local only")
        self.assertEqual(self.logged_calls(), [])

    def test_operator_interruption_during_migration(self):
        (self.base / "interrupt-migration").touch()
        with subprocess.Popen(["bash", "update.sh", "--backup-dir", str(self.backup),
                               "--expected-commit", self.target], cwd=self.repo, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              start_new_session=True) as proc:
            deadline = time.monotonic() + 8
            try:
                while not (self.base / "migration-started").exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue((self.base / "migration-started").exists())
                os.killpg(proc.pid, signal.SIGTERM)
                output, _ = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0, output)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
            self.assert_no_start()
            self.assertTrue((self.repo / "logs/update.resume").is_file())

    def test_concurrent_lock(self):
        import fcntl
        logs = self.repo / "logs"
        logs.mkdir()
        with (logs / "update.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("другое обновление", result.stdout)
        self.assertEqual(self.logged_calls(), [])


if __name__ == "__main__":
    unittest.main()
