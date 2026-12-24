"""Проверки update.sh: только локальный Git и имитация systemd/Python/копии."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "update.sh"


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
        self.write(self.repo / ".gitignore", "logs/\nnvenv/\n.env\n")
        self.write(self.repo / "requirements.txt", "")
        self.write(self.repo / "revision", "old")
        self.write(self.repo / ".env", "SYNTHETIC_ONLY=true\n")
        self.git("add", ".")
        self.git("commit", "-m", "Initial")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "master")
        self.old = self.git("rev-parse", "HEAD").strip()
        self.git("clone", str(self.remote), str(self.publisher), cwd=self.base)
        self.git("checkout", "master", cwd=self.publisher)
        self.git("config", "user.name", "Synthetic", cwd=self.publisher)
        self.git("config", "user.email", "synthetic@example.invalid", cwd=self.publisher)
        self.write(self.publisher / "revision", "new")
        self.git("add", "revision", cwd=self.publisher)
        self.git("commit", "-m", "Release", cwd=self.publisher)
        self.git("push", "origin", "master", cwd=self.publisher)
        self.target = self.git("rev-parse", "HEAD", cwd=self.publisher).strip()
        self.write(self.repo / "nvenv/pyvenv.cfg", "synthetic")
        self.write(self.repo / "nvenv/bin/python", """#!/bin/bash
if [[ "$1" == -c || "$*" == '-m pip --version' ]]; then exit 0; fi
base=$(dirname "$(dirname "$(dirname "$0")")")
printf '%s\n' "$*" >> "$(dirname "$base")/calls"
if [[ "$*" == '-m alembic upgrade head' && -e "$(dirname "$base")/fail-migration" ]]; then
  echo 'synthetic migration failure password=never-log-me' >&2
  exit 7
fi
echo "synthetic $*"
""", executable=True)
        self.write(self.fake / "sudo", """#!/bin/bash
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
      User) id -un ;;
      ActiveState) cat "$TEST_STATE/$unit" 2>/dev/null || echo inactive ;;
      *) exit 3 ;;
    esac ;;
 stop|start)
    echo "$1 $2" >> "$TEST_CALLS"
    if [[ $1 == stop ]]; then echo inactive > "$TEST_STATE/$2"; else
      [[ ! -e "$TEST_ROOT/../fail-start" || "$2" != ks-celery.service ]] || exit 9
      echo active > "$TEST_STATE/$2"
    fi ;;
 is-active) [[ $(cat "$TEST_STATE/$3" 2>/dev/null || echo inactive) == active ]] ;;
 *) exit 3 ;;
esac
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

    def run_update(self):
        return self.run_script("--backup-dir", str(self.backup),
                               "--expected-commit", self.target)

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
            "start ks.service", "start ks-celery.service", "start ks-celery-beat.service",
        ])
        log = self.repo / "logs/update.log"
        self.assertIn("УСПЕХ:", log.read_text())
        self.assertEqual(log.stat().st_mode & 0o077, 0)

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
        count = len(self.logged_calls())

        # Исправили искусственную причину отказа; службы и backup не менялись.
        # Повторный запуск использует тот же проверенный SHA, не делает reset
        # или downgrade, не перезаписывает копию.
        failure.unlink()
        second = self.run_update()
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.logged_calls()[count:], [
            "stop ks-celery-beat.service", "stop ks-celery.service", "stop ks.service",
            "-m pip install --disable-pip-version-check -r requirements.txt",
            "-m pip check", "-m alembic upgrade head", "-m alembic current",
            "start ks.service", "start ks-celery.service", "start ks-celery-beat.service",
        ])
        self.assertEqual((dump.read_bytes(), files.read_bytes()), before)
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "active")

    def test_start_failure_stops_partially_started_services(self):
        (self.base / "fail-start").touch()
        result = self.run_update()
        self.assertEqual(result.returncode, 9, result.stdout)
        self.assertEqual(self.logged_calls()[-3:], [
            "stop ks-celery-beat.service", "stop ks-celery.service", "stop ks.service"])
        for unit in ("ks.service", "ks-celery.service", "ks-celery-beat.service"):
            self.assertEqual((self.state / unit).read_text().strip(), "inactive")

    def test_check_does_not_write_to_checkout_or_touch_services(self):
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
        self.assertIn("files.tar.gz", result.stdout)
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
        self.assertIn("согласованную резервную копию", result.stdout)
        self.assertEqual(self.logged_calls(), [])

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
