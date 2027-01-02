#!/usr/bin/env bash
# Deploy accepted #175 using existing update.sh; installation details are
# operator arguments. No credentials or host-specific configuration here.
set -Eeuo pipefail
umask 077
test "$(id -u)" = 0
if [[ $# != 6 ]]; then
  echo 'Usage: deploy PROJECT_DIR SERVICE_PREFIX BACKUP_ROOT DATABASE PG_BIN READINESS_PORT'; exit 2
fi
project=$1; prefix=$2; backup_root=$3; expected_database=$4; pg_bin=$5; port=$6
old=7ea02190ea5d5aa101b0f831a10e5a5d4b3b3b70
new=63e1d392f0c43027e41a3c281317a8701f57a4ca
run=53267735799
[[ $prefix =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ && $backup_root == /* && -d $backup_root && ! -L $backup_root ]]
[[ $pg_bin == /* && -x $pg_bin/pg_dump && -x $pg_bin/pg_restore ]]
[[ $port =~ ^[0-9]{1,5}$ ]] && ((10#$port >= 1 && 10#$port <= 65535))
cd -- "$project"
web="$prefix.service"; worker="$prefix-celery.service"; beat="$prefix-celery-beat.service"
case "$(git config --get remote.origin.url)" in
  git@github.com:cyrox007/vrn-history.git|git@github.com:cyrox007/vrn-history|ssh://git@github.com/cyrox007/vrn-history.git|ssh://git@github.com/cyrox007/vrn-history|https://github.com/cyrox007/vrn-history.git|https://github.com/cyrox007/vrn-history) ;;
  *) echo 'STOP: другой origin, ничего не изменено'; exit 1;;
esac
test "$(git rev-parse HEAD)" = "$old"
test "$(git symbolic-ref --short HEAD)" = master
git diff --quiet; git diff --cached --quiet
test ! -e logs/update.resume
curl -fsS --max-time 20 "https://api.github.com/repos/cyrox007/vrn-history/actions/runs/$run" | python3 -c 'import json,sys;r=json.load(sys.stdin);print("CI:",r.get("status"),r.get("conclusion"));sys.exit(0 if r.get("head_sha")==sys.argv[1] and r.get("event")=="push" and r.get("status")=="completed" and r.get("conclusion")=="success" else 1)' "$new"
git fetch --no-tags origin refs/heads/master
test "$(git rev-parse 'FETCH_HEAD^{commit}')" = "$new"
git merge-base --is-ancestor "$old" "$new"
git diff --quiet "$old" "$new" -- requirements.txt alembic.ini setting.py database.py ops update.sh scripts/server_update_backup.py
mapfile -t migrations < <(git diff --name-only "$old" "$new" -- alembic)
[[ ${#migrations[@]} == 1 && ${migrations[0]} == alembic/versions/a20_system_mail_settings.py ]]
args=(--service-prefix "$prefix" --expected-commit "$new" --pg-bin "$pg_bin" --readiness-port "$port")
./update.sh --check "${args[@]}"
for unit in "$web" "$worker" "$beat"; do systemctl is-active --quiet "$unit"; done
# Confirm the configured local listener actually belongs to the project web
# service. Read only the service's main PID and bind socket; do not print argv.
mainpid=$(systemctl show --property=MainPID --value "$web")
[[ $mainpid =~ ^[1-9][0-9]*$ ]]
ss -H -ltnp "sport = :$port" | grep -Eq "pid=$mainpid[,)]"
check_phase() {
  env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME="$(getent passwd "$(id -un)" | cut -d: -f6)" nvenv/bin/python -B - "$PWD" "$expected_database" "$port" "$prefix" "$1" <<'PY'
import os, shlex, subprocess, sys
from pathlib import Path
try:
    from dotenv import dotenv_values
    from scripts.server_update_backup import project_config, connection_parameters, revision, connection, check_ready
    project=Path(sys.argv[1]); database=sys.argv[2]; port=int(sys.argv[3]); prefix=sys.argv[4]; phase=sys.argv[5]
    cfg=project_config(project)
    expected_rev='a19_social_links' if phase=='before' else 'a20_system_mail_settings'
    assert connection_parameters(cfg)['dbname']==database and revision(cfg)==expected_rev
    keys=('SYSTEM_SMTP_ADMIN_ENABLED','THEMATIC_EMAIL_PILOT_ENABLED','THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED')
    def off(values):
        assert all(str(values.get(k,'') or '').strip().lower() not in ('true','1','yes','on') for k in keys)
    off(dotenv_values(project/'.env'))
    def pairs(items):
        return dict(x.split('=',1) for x in items if '=' in x and x.split('=',1)[0] in keys)
    off(pairs(subprocess.check_output(['systemctl','show-environment'],text=True,stderr=subprocess.DEVNULL).splitlines()))
    for suffix in ('.service','-celery.service','-celery-beat.service'):
        unit=prefix+suffix
        def prop(name):
            return subprocess.check_output(['systemctl','show','--property='+name,'--value',unit],text=True,stderr=subprocess.DEVNULL).strip()
        off(pairs(shlex.split(prop('Environment'))))
        pid=int(prop('MainPID'));assert pid>1
        current=Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
        off(pairs(x.decode(errors='replace') for x in current));del current
    with connection(cfg) as db:
        assert db.server_version//10000==16
        if phase=='after':
            with db.cursor() as c:
                c.execute('SELECT id, revision, enabled, host, port, security, sender, last_test_at FROM system_mail_settings')
                assert c.fetchall()==[(1,0,False,'',465,'ssl','',None)]
    check_ready(cfg,port)
except Exception:
    print('STOP: database/revision/SMTP-off/readiness guard failed; no credentials printed',file=sys.stderr);sys.exit(1)
print('DATABASE_REVISION_PG16_SMTP_OFF_LOCAL_READY_OK',expected_rev)
PY
}
check_phase before
backup="$backup_root/$prefix-before-175-$(date -u +%Y%m%dT%H%M%SZ)"
test ! -e "$backup"
started_stop=1
on_failure() {
  rc=$?; trap - EXIT
  if (( rc != 0 && started_stop == 1 )); then
    if [[ $(git rev-parse HEAD) == "$old" && ! -e logs/update.resume ]]; then
      echo 'STOP: код прежний, восстанавливаем только службы проекта'
      systemctl start "$web" && systemctl start "$worker" && systemctl start "$beat" || true
    else
      echo 'STOP: проверить HEAD и logs/update.log; автоматического отката БД или reset нет'
    fi
  fi
  exit "$rc"
}
trap on_failure EXIT
systemctl stop "$beat"
systemctl stop "$worker"
systemctl stop "$web"
./update.sh --create-backup "$backup" "${args[@]}"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));sys.exit(0 if d.get("source_commit")==sys.argv[2] and d.get("source_revision")=="a19_social_links" else 1)' "$backup/backup.json" "$old"
git archive --format=tar.gz --output="$backup/code.tar.gz" "$old"
tar -tzf "$backup/code.tar.gz" >/dev/null
(cd "$backup" && sha256sum code.tar.gz > code.sha256 && sha256sum -c code.sha256)
./update.sh --backup-dir "$backup" "${args[@]}"
started_stop=0
test "$(git rev-parse HEAD)" = "$new"
git diff --quiet; git diff --cached --quiet
systemctl is-active "$web" "$worker" "$beat"
check_phase after
printf 'GENEALOGY #175 UPDATE OK: HEAD=%s\nBACKUP=%s\nSMTP AND PILOT OFF; NO MAIL SENT\n' "$new" "$backup"
