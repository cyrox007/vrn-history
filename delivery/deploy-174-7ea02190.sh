#!/usr/bin/env bash
# One-off delivery of the accepted release. Operator supplies installation
# details; no environment credentials, local host addresses or private paths.
set -Eeuo pipefail
umask 077
test "$(id -u)" = 0
if [[ $# != 6 ]]; then
  echo 'Usage: deploy PROJECT_DIR EXPECTED_OLD_SHA SERVICE_PREFIX BACKUP_ROOT EXPECTED_DATABASE EXPECTED_REVISION'; exit 2
fi
project=$1; old=$2; prefix=$3; backup_root=$4; expected_database=$5; expected_revision=$6
[[ $old =~ ^[0-9a-f]{40}$ && $prefix =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ && $backup_root == /* && -d $backup_root && ! -L $backup_root ]]
cd -- "$project"
web="$prefix.service"; worker="$prefix-celery.service"; beat="$prefix-celery-beat.service"
new=7ea02190ea5d5aa101b0f831a10e5a5d4b3b3b70
run=53156155034
case "$(git config --get remote.origin.url)" in
  git@github.com:cyrox007/vrn-history.git|git@github.com:cyrox007/vrn-history|ssh://git@github.com/cyrox007/vrn-history.git|ssh://git@github.com/cyrox007/vrn-history|https://github.com/cyrox007/vrn-history.git|https://github.com/cyrox007/vrn-history) ;;
  *) echo 'STOP: другой origin, ничего не изменено'; exit 1;;
esac
printf 'CURRENT=%s\n' "$(git rev-parse HEAD)"
test "$(git rev-parse HEAD)" = "$old"
test "$(git symbolic-ref --short HEAD)" = master
git diff --quiet
git diff --cached --quiet
curl -fsS --max-time 20 "https://api.github.com/repos/cyrox007/vrn-history/actions/runs/$run" | python3 -c 'import json,sys;r=json.load(sys.stdin);print("CI:",r.get("status"),r.get("conclusion"));sys.exit(0 if r.get("head_sha")==sys.argv[1] and r.get("event")=="push" and r.get("status")=="completed" and r.get("conclusion")=="success" else 1)' "$new"
git fetch --no-tags origin refs/heads/master
test "$(git rev-parse 'FETCH_HEAD^{commit}')" = "$new"
git merge-base --is-ancestor "$old" "$new"
git diff --quiet "$old" "$new" -- requirements.txt alembic alembic.ini setting.py database.py ops update.sh scripts/server_update_backup.py
args=(--service-prefix "$prefix" --expected-commit "$new")
if [[ -x /usr/lib/postgresql/16/bin/pg_dump && -x /usr/lib/postgresql/16/bin/pg_restore ]]; then
  args+=(--pg-bin /usr/lib/postgresql/16/bin)
fi
./update.sh --check "${args[@]}"
test ! -e logs/update.resume
# Reuse the repository's read-only configuration/revision helper. The
# operator supplies the expected identity; nothing prints DB credentials.
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME="$(getent passwd "$(id -un)" | cut -d: -f6)" nvenv/bin/python -B - "$PWD" "$expected_database" "$expected_revision" <<'PY'
import sys
from pathlib import Path
try:
    from scripts.server_update_backup import project_config, connection_parameters, revision
    cfg=project_config(Path(sys.argv[1]))
    if connection_parameters(cfg)["dbname"] != sys.argv[2] or revision(cfg) != sys.argv[3]:
        raise ValueError("unexpected database or revision")
except Exception:
    print("STOP: database/revision guard failed", file=sys.stderr); sys.exit(1)
print("DATABASE_REVISION_OK")
PY
systemctl is-active --quiet "$web"
systemctl is-active --quiet "$worker"
systemctl is-active --quiet "$beat"
backup="$backup_root/$prefix-before-174-$(date -u +%Y%m%dT%H%M%SZ)"
test ! -e "$backup"
started_stop=1
on_failure() {
  rc=$?
  trap - EXIT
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
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));sys.exit(0 if d.get("source_commit")==sys.argv[2] and d.get("source_revision")==sys.argv[3] else 1)' "$backup/backup.json" "$old" "$expected_revision"
git archive --format=tar.gz --output="$backup/code.tar.gz" "$old"
tar -tzf "$backup/code.tar.gz" >/dev/null
(cd "$backup" && sha256sum code.tar.gz > code.sha256 && sha256sum -c code.sha256)
./update.sh --backup-dir "$backup" "${args[@]}"
started_stop=0
test "$(git rev-parse HEAD)" = "$new"
git diff --quiet
git diff --cached --quiet
systemctl is-active "$web" "$worker" "$beat"
printf 'HEAD=%s\nBACKUP=%s\n' "$new" "$backup"
# Проверка прямых публичных маршрутов и точных байтов новой графики/скрипта.
# При ошибке HTTPS код/данные не откатываются автоматически.
verify=$(mktemp -d "$backup/https.XXXXXXXX")
base=https://genealogiya-i-cerkov.ru
fetch() { local path=$1 file=$2 code; code=$(curl -fsS --retry 2 --retry-all-errors --retry-delay 2 --connect-timeout 5 --max-time 20 -o "$file" -w '%{http_code}' "$base$path"); test "$code" = 200; }
fetch / "$verify/home.html"
grep -Fq 'id="mobile-sections"' "$verify/home.html"
grep -Fq 'hero__ornament' "$verify/home.html"
grep -Fq 'home-engraving.webp' "$verify/home.html"
for path in static/images/home-engraving.webp static/images/home-engraving-mobile.webp static/images/home-paper.webp static/js/dictionary-tooltip.js; do
  fetch "/$path?v=${new:0:8}" "$verify/${path##*/}"
  cmp -s "$path" "$verify/${path##*/}"
done
fetch /alphabetical_list "$verify/alphabet.html"
grep -Fq 'alphabet-nav-wrap' "$verify/alphabet.html"
fetch /sources/ "$verify/sources.html"
fetch /dictionary/ "$verify/dictionary.html"
fetch /map "$verify/map.html"
fetch /sitemap.xml "$verify/sitemap.xml"
grep -Fq '<urlset' "$verify/sitemap.xml"
echo 'GENEALOGY #174 UPDATE OK: HEAD, local units, HTTPS pages, new artwork/script bytes verified'
