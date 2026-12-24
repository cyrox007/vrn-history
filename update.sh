#!/usr/bin/env bash
# Обновление установленного экземпляра. Не запускается автоматически.
set -Eeuo pipefail
umask 077

usage() {
    cat <<'HELP'
Использование:
  ./update.sh --check [--service-prefix ks] [--venv nvenv] [--expected-commit SHA]
  ./update.sh --backup-dir /путь/к/копии [--service-prefix ks] [--venv nvenv] [--expected-commit SHA]

--check        Только предварительная проверка (включая git fetch), без простоя.
--backup-dir   Проверенная копия database.dump + files.tar.gz вне проекта.
                Сначала остановите службы и сделайте согласованный снимок.
--venv         Существующее Python 3.12 окружение внутри проекта.
--service-prefix Имена служб: <prefix>.service, <prefix>-celery.service,
                <prefix>-celery-beat.service.
HELP
}

check_only=false
backup_dir=
prefix=ks
venv=nvenv
expected_commit=
while (($#)); do
    case "$1" in
        --check) check_only=true; shift ;;
        --backup-dir|--service-prefix|--venv|--expected-commit)
            (($# >= 2)) || { echo "Не указано значение $1" >&2; exit 2; }
            case "$1" in
                --backup-dir) backup_dir=$2 ;;
                --service-prefix) prefix=$2 ;;
                --venv) venv=$2 ;;
                --expected-commit) expected_commit=$2 ;;
            esac
            shift 2 ;;
        --help|-h) usage; exit 0 ;;
        *) echo "Неизвестный параметр: $1" >&2; usage >&2; exit 2 ;;
    esac
done
[[ $prefix =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || { echo "Некорректное имя служб" >&2; exit 2; }
[[ $venv =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "Некорректное имя окружения" >&2; exit 2; }
[[ -z $expected_commit || $expected_commit =~ ^[0-9a-fA-F]{40}$ ]] || { echo "Укажите полный SHA коммита" >&2; exit 2; }

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
root=$(pwd -P)
[[ -d .git || -f .git ]] || { echo "Скрипт должен находиться в корне Git-проекта" >&2; exit 1; }
[[ ! -L logs ]] || { echo "logs не должен быть символической ссылкой" >&2; exit 1; }
mkdir -p logs
logfile=$root/logs/update.log
lockfile=$root/logs/update.lock
for file in "$logfile" "$lockfile"; do
    [[ ! -L $file && ( ! -e $file || -f $file ) ]] || { echo "Небезопасный путь журнала или блокировки" >&2; exit 1; }
    touch -- "$file"
    chmod go-rwx -- "$file"
done

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*" | tee -a "$logfile"; }
exec 9>>"$lockfile"
if ! flock -n 9; then
    log "ОТКАЗ: другое обновление уже выполняется"
    exit 1
fi

phase=preflight
web=$prefix.service
worker=$prefix-celery.service
beat=$prefix-celery-beat.service
services=("$beat" "$worker" "$web")
systemctl_cmd=(systemctl)
if ((EUID != 0)); then
    systemctl_cmd=(sudo -n systemctl)
fi

# Не выводим сами команды, параметры подключения, содержимое .env или списки
# файлов резервной копии. Обычный вывод шагов сохраняется с маскировкой URL с
# учётными данными и явных параметров пароля/токена; журнал всё равно приватный.
redact() {
    sed -E \
        -e 's#[[:alpha:]][[:alnum:].+-]*://[^[:space:]]+#[URL скрыт]#g' \
        -e 's#((password|passwd|secret|token|api[_-]?key)[[:space:]]*[=:][[:space:]]*)[^[:space:],;]+#\1[скрыто]#Ig' \
        -e '/\[parameters:/I s#.*#[параметры SQL скрыты]#'
}

run_step() {
    local label=$1 code
    shift
    log "НАЧАЛО: $label"
    if "$@" 2>&1 | redact | tee -a "$logfile"; then
        log "OK: $label"
    else
        code=$?
        log "ОШИБКА ($code): $label"
        return "$code"
    fi
}

finish() {
    local code=$1
    trap - EXIT
    if ((code != 0)); then
        if [[ $phase == starting ]]; then
            # После неудачного запуска не оставляем частично работающий выпуск.
            for unit in "${services[@]}"; do
                run_step "Остановить $unit после ошибки запуска" "${systemctl_cmd[@]}" stop "$unit" || true
            done
        fi
        log "ОБНОВЛЕНИЕ ПРЕРВАНО (код $code, этап $phase)."
        if [[ $phase != preflight ]]; then
            log "Не запускайте службы вручную до устранения причины; автоматического отката БД нет. Проверьте состояние всех служб и журнал."
        fi
    else
        log "УСПЕХ: ${phase}"
    fi
    exit "$code"
}
trap 'finish "$?"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
fail() { log "ОТКАЗ: $*"; exit 1; }

log "=== Проверка обновления проекта ==="
for cmd in git flock tee sed realpath systemctl; do
    command -v "$cmd" >/dev/null || fail "Нет команды $cmd"
done
if ((EUID != 0)); then
    command -v sudo >/dev/null || fail "Нет sudo для управления systemd"
fi

[[ $(git symbolic-ref --quiet --short HEAD) == master ]] || fail "Рабочая ветка должна быть master"
git diff --quiet -- && git diff --cached --quiet -- || fail "Есть незакоммиченные изменения отслеживаемых файлов"
old=$(git rev-parse --verify HEAD)
run_step "Получить origin/master" git fetch --no-tags origin refs/heads/master
target=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
git merge-base --is-ancestor "$old" "$target" || fail "Локальная master расходится с origin/master; автоматического исправления нет"
[[ -z $expected_commit || ${target,,} == ${expected_commit,,} ]] || fail "Удалённый коммит не совпал с ожидаемым SHA"
log "Текущий коммит: $old; целевой: $target"

python=$root/$venv/bin/python
[[ -f $root/$venv/pyvenv.cfg && -x $python ]] || fail "Сначала подготовьте существующее окружение $venv"
"$python" -c 'import sys; assert sys.version_info[:2] == (3, 12) and sys.prefix != sys.base_prefix' >/dev/null 2>&1 || fail "Требуется виртуальное окружение Python 3.12"
"$python" -m pip --version >/dev/null 2>&1 || fail "pip недоступен в выбранном окружении"
[[ -r $root/.env ]] || fail "Файл .env отсутствует или недоступен"

service_user=
for unit in "${services[@]}"; do
    # ExecStart/EnvironmentFiles могут содержать приватные параметры. Не
    # печатаем полученные значения, проверяем только расположение программы.
    loaded=$(systemctl show --property=LoadState --value "$unit") || fail "Не удалось прочитать $unit"
    [[ $loaded == loaded ]] || fail "Служба $unit не загружена"
    workdir=$(systemctl show --property=WorkingDirectory --value "$unit")
    [[ $workdir == "$root" ]] || fail "WorkingDirectory $unit не соответствует каталогу проекта"
    start=$(systemctl show --property=ExecStart --value "$unit")
    [[ $start == "{ path=$root/$venv/bin/"* ]] || fail "ExecStart $unit не использует $venv напрямую"
    envfiles=$(systemctl show --property=EnvironmentFiles --value "$unit")
    [[ -z $envfiles || $envfiles == "$root/.env (ignore_errors=no)" || $envfiles == "$root/.env (ignore_errors=yes)" ]] ||
        fail "EnvironmentFile $unit отличается от .env; проверьте настройки перед миграцией"
    unit_environment=$(systemctl show --property=Environment --value "$unit")
    [[ ! $unit_environment =~ (^|[[:space:]\"])DB_(HOST|PORT|NAME|USER|PASSWORD)= ]] ||
        fail "Служба $unit задаёт DB_* напрямую; согласуйте настройки .env"
    user=$(systemctl show --property=User --value "$unit")
    user=${user:-root}
    if [[ -z $service_user ]]; then service_user=$user; fi
    [[ $user == "$service_user" ]] || fail "Службы работают от разных пользователей; согласуйте запуск миграции вручную"
done
# Миграции запускаются с правами приложения и без унаследованных DB_*
# переменных оболочки. Конфигурацию читает штатный setting.py из .env.
runtime=()
if [[ $service_user != "$(id -un)" ]]; then
    ((EUID == 0)) || fail "Запустите скрипт от пользователя служб или root"
    command -v runuser >/dev/null || fail "Нет runuser"
    runtime=(runuser -u "$service_user" --)
fi
"${runtime[@]}" test -r "$root/.env" || fail "Пользователь служб не может прочитать .env"
"${runtime[@]}" test -x "$python" || fail "Пользователь служб не может запустить Python"
if $check_only; then
    phase='предварительная проверка завершена, службы не изменены'
    exit 0
fi

[[ -n $backup_dir ]] || fail "Укажите --backup-dir с проверенной резервной копией"
command -v pg_restore >/dev/null && command -v tar >/dev/null || fail "Нет pg_restore или tar для проверки копии"
backup_dir=$(realpath -e -- "$backup_dir") || fail "Каталог резервной копии не найден"
[[ $backup_dir != "$root" && $backup_dir != "$root/"* ]] || fail "Копия должна храниться вне проекта"
[[ -s $backup_dir/database.dump && -s $backup_dir/files.tar.gz ]] || fail "Не найдены непустые database.dump и files.tar.gz"
pg_restore --list "$backup_dir/database.dump" >/dev/null 2>&1 || fail "pg_restore не смог прочитать копию БД"
tar -tzf "$backup_dir/files.tar.gz" >/dev/null 2>&1 || fail "tar не смог прочитать архив файлов"
log "Структура резервной копии читается (полноценное восстановление проверяется отдельно)"
# Снимок должен быть сделан после остановки принимающих записи процессов.
# Нельзя обещать согласованность ранее снятой копии при работающих службах.
for unit in "${services[@]}"; do
    [[ $(systemctl show --property=ActiveState --value "$unit") == inactive ]] ||
        fail "Сначала остановите $unit и сделайте согласованную резервную копию"
done

phase=stopping
for unit in "${services[@]}"; do
    run_step "Остановить $unit" "${systemctl_cmd[@]}" stop "$unit"
done
for unit in "${services[@]}"; do
    [[ $(systemctl show --property=ActiveState --value "$unit") == inactive ]] || fail "$unit не остановлена"
done

phase=updating
run_step "Обновить код fast-forward" git merge --ff-only "$target"
[[ $(git rev-parse --verify HEAD) == "$target" ]] || fail "Фактический HEAD не совпал с целевым"
run_step "Установить зависимости" "$python" -m pip install --disable-pip-version-check -r requirements.txt
run_step "Проверить зависимости" "$python" -m pip check
# Не выполняем downgrade, очистку Redis, пересоздание окружения и не
# запускаем сервисы, если миграция завершилась ошибкой.
phase=migrating
run_step "Alembic upgrade head" "${runtime[@]}" env -i PATH=/usr/bin:/bin LANG=C.UTF-8 "$python" -m alembic upgrade head
run_step "Текущая ревизия Alembic" "${runtime[@]}" env -i PATH=/usr/bin:/bin LANG=C.UTF-8 "$python" -m alembic current

phase=starting
for unit in "$web" "$worker" "$beat"; do
    run_step "Запустить $unit" "${systemctl_cmd[@]}" start "$unit"
    systemctl is-active --quiet "$unit" || fail "$unit не активна после запуска"
done
for unit in "${services[@]}"; do
    systemctl is-active --quiet "$unit" || fail "$unit не активна после запуска всех служб"
done
phase="обновление завершено; HEAD $target"
log "Проверьте вход в админку, публичные страницы и журнал служб."
