"""Согласованная копия и проверка паспорта для update.sh."""
import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import secrets
import sys
import tarfile
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

MAX_AGE = timedelta(hours=24)
PASSPORT = "backup.json"
NAMES = ("database.dump", "files.tar.gz")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REV = re.compile(r"[A-Za-z0-9_]{1,64}")
TIME = "%Y-%m-%dT%H:%M:%SZ"


class BackupError(RuntimeError):
    pass


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def project_config(root):
    # Импортируем действующий setting.py до смены версии. Не исполняем
    # .env как shell и не выдаём значения конфигурации в журнал.
    sys.path.insert(0, str(root))
    from setting import config
    return config


def git_sha(root):
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                                   stderr=subprocess.DEVNULL, text=True).strip()


def connection_parameters(config):
    # Сверяем фактический URL ORM/Alembic и отдельные DB_* параметры
    # pg_dump. Не допускаем неоднозначный DSN (например, неэкранированный
    # специальный символ в пароле). Не записываем его даже в паспорт.
    from sqlalchemy.engine import make_url
    url = make_url(config.database_url())
    params = {"host": str(config.DB_HOST), "port": int(config.DB_PORT),
              "dbname": str(config.DB_NAME), "user": str(config.DB_USER),
              "password": str(config.DB_PASSWORD)}
    if (url.drivername not in ("postgresql", "postgresql+psycopg2") or url.query
            or (url.host, url.port, url.database, url.username, url.password)
            != tuple(params.values())):
        raise BackupError("Параметры PostgreSQL не совпадают с эффективным URL ORM/Alembic")
    return params


def connection(config):
    import psycopg2
    return closing(psycopg2.connect(**connection_parameters(config),
                                    connect_timeout=5, options="-c default_transaction_read_only=on"))


def connection_revision(db):
    with db.cursor() as curs:
        curs.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        rows = curs.fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not REV.fullmatch(rows[0][0]):
        raise BackupError("Требуется одна однозначная ревизия Alembic")
    return rows[0][0]


def revision(config):
    with connection(config) as db:
        return connection_revision(db)


def fingerprint(salt, values):
    # Случайная соль не позволяет сопоставлять одинаковые отпечатки разных
    # копий. Не включаем пароль и другие секреты даже в хеш.
    return hashlib.sha256(json.dumps([salt, values], separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()


def database_identity(db, config, salt):
    params = connection_parameters(config)
    nonsecret = [params[name] for name in ("host", "port", "dbname", "user")]
    import psycopg2
    try:
        with db.cursor() as curs:
            curs.execute("""
                SELECT c.system_identifier::text, d.oid::text,
                       current_database(), current_user,
                       inet_server_addr()::text, inet_server_port(),
                       current_schema(), current_schemas(true)
                FROM pg_catalog.pg_control_system() AS c
                CROSS JOIN pg_catalog.pg_database AS d
                WHERE d.datname = current_database()
            """)
            row = curs.fetchone()
    except psycopg2.errors.InsufficientPrivilege:
        raise BackupError("Нет права EXECUTE на pg_catalog.pg_control_system() для проверки идентичности БД") from None
    if not row or len(row) != 8 or not row[0] or not row[1]:
        raise BackupError("Не удалось однозначно определить кластер и базу PostgreSQL")
    return {"salt": salt, "database": fingerprint(salt, list(row)),
            "configuration": fingerprint(salt, nonsecret)}


def verify_database(config, expected):
    with connection(config) as db:
        observed = database_identity(db, config, expected["salt"])
        if observed != expected:
            raise BackupError("База PostgreSQL или конфигурация подключения отличаются от паспорта")
        return connection_revision(db)


def server_major(config):
    with connection(config) as db:
        return db.server_version // 10000


def require_pg_clients(config):
    major = server_major(config)
    with connection(config) as db:
        database_identity(db, config, secrets.token_hex(32))
    # pg_dump более новой major может добавить команды, не понимаемые
    # исходной версией СУБД (например transaction_timeout). Требуем точное
    # совпадение, чтобы копия была пригодна для восстановления на этой версии.
    for name in ("pg_dump", "pg_restore"):
        output = subprocess.check_output([name, "--version"], stderr=subprocess.DEVNULL, text=True)
        match = re.search(r"PostgreSQL\) (\d+)", output)
        if not match or int(match.group(1)) != major:
            raise BackupError(f"Нужны pg_dump и pg_restore PostgreSQL {major}, укажите --pg-bin")


def check_archives(dest):
    subprocess.run(["pg_restore", "--list", str(dest / NAMES[0])],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    subprocess.run(["tar", "-tzf", str(dest / NAMES[1])],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def pg_env(config):
    # Секрет не передаётся аргументом subprocess / не печатается в журнал.
    return {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8",
            "PGHOST": str(config.DB_HOST), "PGPORT": str(config.DB_PORT),
            "PGDATABASE": str(config.DB_NAME), "PGUSER": str(config.DB_USER),
            "PGPASSWORD": str(config.DB_PASSWORD), "PGCONNECT_TIMEOUT": "5"}


def no_links(path):
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.exists():
        raise BackupError("Постоянный путь отсутствует или является ссылкой")
    if path.is_dir():
        for folder, dirs, files in os.walk(path, followlinks=False):
            if (any((Path(folder) / child).is_symlink() for child in dirs + files)
                    or any(not (Path(folder) / child).is_file() for child in files)):
                raise BackupError("В медиа обнаружена ссылка; проверьте внешний путь вручную")


def create_backup(root, dest, config, check_stopped):
    """Только новая копия: нельзя создать паспорт для прежних архивов."""
    root = root.resolve()
    dest = dest.absolute()
    if any(p.is_symlink() for p in (dest, *dest.parents)):
        raise BackupError("Путь копии не должен проходить через символическую ссылку")
    dest = dest.resolve()
    paths = [(root / ".env", ".env"),
             (Path(config.UPLOAD_FOLDER), "previews"),
             (Path(config.AVATARS_FOLDER), "avatars")]
    if dest == root or root in dest.parents or any(
            p.resolve() == dest or p.resolve() in dest.parents for p, _ in paths):
        raise BackupError("Копия должна быть вне проекта и каталогов медиа")
    for p, _ in paths:
        no_links(p)
    if not paths[0][0].is_file() or any(not p.is_dir() for p, _ in paths[1:]):
        raise BackupError("Не найдены .env или настроенные каталоги медиа")
    if dest.exists():
        raise FileExistsError("Копия должна создаваться в новом каталоге")
    state = check_stopped()
    require_pg_clients(config)
    src = git_sha(root)
    if not SHA.fullmatch(src):
        raise BackupError("Не удалось определить исходный коммит")
    # mkdir не перезаписывает существующий каталог. Незавершённая копия
    # остаётся без паспорта и не принимается обновлятором.
    dest.mkdir(mode=0o700, parents=False, exist_ok=False)
    # Одна read-only snapshot-транзакция идентифицирует именно базу,
    # которую читает pg_dump. PostgreSQL не импортирует snapshot из иной
    # базы; смена конфигурации/идентичности после снимка также отклоняется.
    with connection(config) as db:
        db.set_session(isolation_level="REPEATABLE READ", readonly=True)
        db_identity = database_identity(db, config, secrets.token_hex(32))
        rev = connection_revision(db)
        with db.cursor() as curs:
            curs.execute("SELECT pg_catalog.pg_export_snapshot()")
            snapshot = curs.fetchone()[0]
        with (dest / NAMES[0]).open("xb") as dump:
            os.fchmod(dump.fileno(), 0o600)
            subprocess.run(["pg_dump", "--format=custom", "--no-password", "--snapshot=" + snapshot],
                           env=pg_env(config), stdout=dump, stderr=subprocess.DEVNULL, check=True)
    with (dest / NAMES[1]).open("xb") as files:
        os.fchmod(files.fileno(), 0o600)
        with tarfile.open(fileobj=files, mode="w:gz") as archive:
            for path, name in paths:
                archive.add(path, arcname=name, recursive=True)
    if check_stopped() != state:
        raise BackupError("Службы меняли состояние во время резервирования")
    if git_sha(root) != src or verify_database(config, db_identity) != rev:
        raise BackupError("Исходный коммит или ревизия изменились при резервировании")
    for name in NAMES:
        if not (dest / name).stat().st_size:
            raise BackupError("Архив пуст")
    check_archives(dest)
    sums = {name: digest(dest / name) for name in NAMES}
    if check_stopped() != state or git_sha(root) != src or verify_database(config, db_identity) != rev:
        raise BackupError("Исходное состояние изменилось во время резервирования")
    passport = {"version": 2, "database_identity": db_identity, "service_state": state, "source_commit": src, "source_revision": rev,
                "created_at": datetime.now(timezone.utc).strftime(TIME),
                "sha256": sums}
    with (dest / PASSPORT).open("x", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(passport, file, indent=2, sort_keys=True)
        file.write("\n")
    return passport


def validated_passport(dest, now=None):
    dest = dest.absolute()
    if any(p.is_symlink() for p in (dest, *dest.parents)):
        raise BackupError("Путь копии не должен проходить через символическую ссылку")
    path = dest / PASSPORT
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise BackupError("Нет корректного паспорта резервной копии")
    def unique_pairs(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise BackupError("Повторяющееся поле паспорта")
            result[key] = val
        return result
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(data, dict) or set(data) != {
            "version", "source_commit", "source_revision", "created_at", "sha256", "service_state", "database_identity"}:
        raise BackupError("Некорректная схема паспорта")
    fields = [(data["source_commit"], SHA), (data["source_revision"], REV)]
    if type(data["version"]) is not int or data["version"] != 2 or any(
            not isinstance(v, str) or not p.fullmatch(v) for v, p in fields):
        raise BackupError("Некорректные исходные реквизиты паспорта")
    db_identity = data["database_identity"]
    if (not isinstance(db_identity, dict)
            or set(db_identity) != {"salt", "database", "configuration"}
            or any(not isinstance(value, str) or not DIGEST.fullmatch(value)
                   for value in db_identity.values())):
        raise BackupError("Некорректный отпечаток базы PostgreSQL")
    if not isinstance(data["created_at"], str):
        raise BackupError("Некорректное время копии")
    created = datetime.strptime(data["created_at"], TIME).replace(tzinfo=timezone.utc)
    if created.strftime(TIME) != data["created_at"]:
        raise BackupError("Требуется точное UTC время")
    now = now or datetime.now(timezone.utc)
    if created > now + timedelta(minutes=1) or now - created > MAX_AGE:
        raise BackupError("Копия устарела или имеет дату в будущем (24 часа)")
    state = data["service_state"]
    if (not isinstance(state, dict) or set(state) != {"boot_id", "units"}
            or not isinstance(state["boot_id"], str)
            or not re.fullmatch(r"[a-f0-9-]{36}", state["boot_id"])
            or not isinstance(state["units"], dict) or len(state["units"]) != 3
            or any(not isinstance(unit, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.service", unit)
                   or not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{1,20}", stamp)
                   for unit, stamp in state["units"].items())):
        raise BackupError("Некорректный снимок состояния служб")
    sums = data["sha256"]
    if not isinstance(sums, dict) or set(sums) != set(NAMES):
        raise BackupError("Нет контрольных сумм обоих архивов")
    for name in NAMES:
        file = dest / name
        value = sums[name]
        if (file.is_symlink() or not file.is_file() or not file.stat().st_size
                or not isinstance(value, str) or not DIGEST.fullmatch(value)
                or digest(file) != value):
            raise BackupError("Контрольная сумма архива не совпала")
    return data, digest(path)


def check_ready(config, port):
    canonical = urlsplit(config.PUBLIC_BASE_URL)
    host = canonical.hostname
    if not host or not 1 <= port <= 65535:
        raise BackupError("Некорректная настройка локальной проверки")
    # Реальный GET / с каноническим Host, без прокси, DNS, переходов по
    # Location или сетевых обращений куда-либо кроме 127.0.0.1.
    for attempt in range(10):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", "/", headers={"Host": host, "Connection": "close"})
            response = conn.getresponse()
            if (response.status == 200 and "text/html" in response.getheader("Content-Type", "")
                    and response.read(1)):
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        if attempt != 9:
            time.sleep(2)
    raise BackupError("Локальная публичная страница не готова (HTTP 200 не получен)")


def services_stopped(prefix):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", prefix or ""):
        raise BackupError("Не указаны проверяемые службы")
    stamps = {}
    for suffix in ("-celery-beat", "-celery", ""):
        unit = prefix + suffix + ".service"
        def prop(name):
            return subprocess.check_output(
                ["systemctl", "show", "--property=" + name, "--value", unit],
                stderr=subprocess.DEVNULL, text=True).strip()
        if prop("ActiveState") != "inactive":
            raise BackupError("Службы не были остановлены во время резервирования")
        stamp = prop("InactiveEnterTimestampMonotonic")
        if not re.fullmatch(r"[0-9]{1,20}", stamp):
            raise BackupError("Нельзя подтвердить время остановки службы")
        stamps[unit] = stamp
    return {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "units": stamps}


def verify_for_update(dest, prefix, config, resume=False):
    data, identity = validated_passport(dest)
    observed = services_stopped(prefix)
    if not resume and observed != data["service_state"]:
        raise BackupError("Состояние служб изменилось после резервирования")
    if set(observed["units"]) != set(data["service_state"]["units"]):
        raise BackupError("Паспорт относится к другому набору служб")
    current_revision = verify_database(config, data["database_identity"])
    return data, identity, current_revision


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("create", "verify", "revision", "ready", "clients", "database"))
    parser.add_argument("root", type=Path)
    parser.add_argument("value", nargs="?")
    parser.add_argument("--service-prefix")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--expected-revision")
    parser.add_argument("--passport-digest")
    args = parser.parse_args()
    try:
        config = project_config(args.root)
        if args.action == "verify":
            data, identity, current_revision = verify_for_update(
                Path(args.value), args.service_prefix, config, args.resume)
            check_archives(Path(args.value))
            print(data["source_commit"], data["source_revision"], identity, current_revision)
        elif args.action == "database":
            data, identity = validated_passport(Path(args.value))
            if identity != args.passport_digest or verify_database(config, data["database_identity"]) != args.expected_revision:
                raise BackupError("Паспорт или ревизия изменились после предварительной проверки")
        else:
            if args.action == "create":
                create_backup(args.root, Path(args.value), config,
                              lambda: services_stopped(args.service_prefix))
            elif args.action == "revision":
                print(revision(config))
            elif args.action == "clients":
                require_pg_clients(config)
            else:
                check_ready(config, int(args.value))
        return 0
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        # Не печатаем исключения драйвера, пути, DSN, данные SQL и .env.
        print("Ошибка резервирования или проверки; проверьте параметры и права.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
