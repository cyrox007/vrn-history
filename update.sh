#!/usr/bin/env bash
# Обновление установленного экземпляра. Не запускается автоматически.
set -Eeuo pipefail
umask 077

usage() {
    cat <<'HELP'
Использование:
  ./update.sh --check [--service-prefix ks] [--venv nvenv] [--expected-commit SHA]
  ./update.sh --create-backup /новый/каталог [--service-prefix ks] [--venv nvenv]
  ./update.sh --backup-dir /путь/к/копии --expected-commit SHA [--readiness-port 8000]
  ./update.sh --backup-dir /путь/к/копии --expected-commit SHA --resume --expected-revision REV

--check        Только предварительная проверка (включая git fetch), без простоя.
--create-backup Создать новую копию с паспортом (службы остановлены).
--backup-dir   Свежая проверенная копия с паспортом backup.json вне проекта.
                Сначала остановите службы и сделайте согласованный снимок.
--venv         Существующее Python 3.12 окружение внутри проекта.
--service-prefix Имена служб: <prefix>.service, <prefix>-celery.service,
                <prefix>-celery-beat.service.
--project-dir  Корень проекта (для первого запуска из отдельного каталога).
--resume       Явное продолжение после проверки состояния БД и причины отказа.
--expected-revision Текущая однозначная ревизия Alembic при продолжении.
--readiness-port Локальный HTTP порт Gunicorn (127.0.0.1), по умолчанию 8000.
--pg-bin       Каталог pg_dump/pg_restore той же major версии PostgreSQL.
HELP
}

check_only=false
backup_dir=
create_dir=
project_dir=
resume=false
expected_revision=
readiness_port=8000
pg_bin=
prefix=ks
venv=nvenv
expected_commit=
while (($#)); do
    case "$1" in
        --check) check_only=true; shift ;;
        --resume) resume=true; shift ;;
        --backup-dir|--create-backup|--project-dir|--service-prefix|--venv|--expected-commit|--expected-revision|--readiness-port|--pg-bin)
            (($# >= 2)) || { echo "Не указано значение $1" >&2; exit 2; }
            case "$1" in
                --backup-dir) backup_dir=$2 ;;
                --create-backup) create_dir=$2 ;;
                --project-dir) project_dir=$2 ;;
                --expected-revision) expected_revision=$2 ;;
                --readiness-port) readiness_port=$2 ;;
                --pg-bin) pg_bin=$2 ;;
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

[[ $readiness_port =~ ^[0-9]{1,5}$ ]] && ((10#$readiness_port >= 1 && 10#$readiness_port <= 65535)) ||
    { echo "Некорректный локальный порт" >&2; exit 2; }
if $check_only || [[ -n $create_dir ]]; then
    [[ -z $backup_dir ]] && ! $resume && [[ -z $expected_revision ]] ||
        { echo "Режимы взаимоисключающие" >&2; exit 2; }
    if $check_only && [[ -n $create_dir ]]; then echo "Режимы взаимоисключающие" >&2; exit 2; fi
else
    [[ -n $expected_commit && -n $backup_dir ]] ||
        { echo "Обязательны --expected-commit и --backup-dir" >&2; exit 2; }
fi
if $resume; then
    [[ $expected_revision =~ ^[A-Za-z0-9_]{1,64}$ ]] ||
        { echo "При --resume обязательна --expected-revision" >&2; exit 2; }
else
    [[ -z $expected_revision ]] || { echo "--expected-revision только при --resume" >&2; exit 2; }
fi

tool_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "${project_dir:-$tool_dir}"
root=$(pwd -P)
helper=$tool_dir/scripts/server_update_backup.py
[[ -r $helper ]] || { echo "Помощник резервного копирования отсутствует" >&2; exit 1; }
[[ -d .git || -f .git ]] || { echo "Скрипт должен находиться в корне Git-проекта" >&2; exit 1; }
[[ ! -L logs ]] || { echo "logs не должен быть символической ссылкой" >&2; exit 1; }
mkdir -p logs
logfile=$root/logs/update.log
lockfile=$root/logs/update.lock
resume_file=$root/logs/update.resume
[[ ! -L $resume_file && ( ! -e $resume_file || -f $resume_file ) ]] || { echo "Некорректный файл продолжения" >&2; exit 1; }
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
operator_uid=$(id -u)
if ! $check_only && [[ -z $create_dir && $operator_uid != 0 ]]; then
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
        local codes=("${PIPESTATUS[@]}")
        code=${codes[0]}
        ((code != 0)) || code=${codes[1]}
        ((code != 0)) || code=${codes[2]}
        log "ОШИБКА ($code): $label; команда=${codes[0]}, маскирование=${codes[1]}, журнал=${codes[2]}" || true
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
if ! $check_only && [[ -z $create_dir && $operator_uid != 0 ]]; then
    command -v sudo >/dev/null || fail "Нет sudo для управления systemd"
fi

[[ $(git symbolic-ref --quiet --short HEAD) == master ]] || fail "Рабочая ветка должна быть master"
git diff --quiet -- && git diff --cached --quiet -- || fail "Есть незакоммиченные изменения отслеживаемых файлов"
old=$(git rev-parse --verify HEAD)
if $resume; then
    # Запись создана до смены кода после проверки исходного master.
    # Новые релизы не должны менять уже подтверждённую цель продолжения.
    [[ -f $resume_file ]] || fail "Нет записи о прерванном обновлении"
    mapfile -t resume_lines < "$resume_file"
    [[ ${#resume_lines[@]} == 1 ]] || fail "Некорректная запись продолжения"
    read -r saved_source saved_revision saved_target saved_digest extra <<< "${resume_lines[0]}"
    [[ -z $extra && $saved_source =~ ^[0-9a-f]{40}$ && $saved_target =~ ^[0-9a-f]{40}$
        && $saved_revision =~ ^[A-Za-z0-9_]{1,64}$ && $saved_digest =~ ^[0-9a-f]{64}$
        && $saved_target == ${expected_commit,,} ]] || fail "Продолжение возможно только с записанным SHA"
    target=$(git rev-parse --verify "$saved_target^{commit}") || fail "Сохранённый целевой коммит отсутствует локально"
    [[ $target == "$saved_target" && ( $old == "$saved_source" || $old == "$target" ) ]] ||
        fail "Checkout не соответствует прерванному обновлению"
    git merge-base --is-ancestor "$saved_source" "$target" || fail "Сохранённая цель не является fast-forward источника"
else
    run_step "Получить origin/master" git fetch --no-tags origin refs/heads/master
    target=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
    git merge-base --is-ancestor "$old" "$target" || fail "Локальная master расходится с origin/master; автоматического исправления нет"
    [[ -z $expected_commit || ${target,,} == ${expected_commit,,} ]] || fail "Удалённый коммит не совпал с ожидаемым SHA"
fi
log "Текущий коммит: $old; целевой: $target"
# Сравниваем только пути, которые входящая версия добавляет или меняет.
# Git тоже не перезапишет untracked; здесь обнаруживаем конфликт до простоя.
check_untracked() {
    local path parent
    while IFS= read -r -d '' path; do
        if [[ $(git cat-file -t "$old:$path" 2>/dev/null || true) != blob ]]; then
            [[ ! -e $path && ! -L $path ]] || return 1
        fi
        parent=$path
        while [[ $parent == */* ]]; do
            parent=${parent%/*}
            [[ ! -L $parent && ( ! -e $parent || -d $parent ) ]] || return 1
        done
    done
}
git diff --name-only --no-renames --diff-filter=AMT -z "$old" "$target" | check_untracked ||
    fail "Входящие файлы конфликтуют с локальными неотслеживаемыми путями; сохраните их вне checkout"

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
runtime_unavailable=false
if [[ $service_user != "$(id -un)" ]]; then
    if [[ $operator_uid != 0 ]]; then
        $check_only || fail "Запустите скрипт от пользователя служб или root"
        runtime_unavailable=true
        log "Read-only проверка: права другого пользователя служб будут проверены при фактическом обновлении"
    else
        command -v runuser >/dev/null || fail "Нет runuser"
        runtime=(runuser -u "$service_user" --)
    fi
fi
service_home=$(getent passwd "$service_user" | cut -d: -f6)
[[ -n $service_home ]] || fail "Нет домашнего каталога пользователя служб"
runtime_env=("${runtime[@]}" env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME="$service_home" PIP_NO_CACHE_DIR=1)
if ! $runtime_unavailable; then
    "${runtime[@]}" test -r "$root/.env" || fail "Пользователь служб не может прочитать .env"
    "${runtime[@]}" test -x "$python" || fail "Пользователь служб не может запустить Python"
    purelib=$("${runtime_env[@]}" "$python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))') ||
        fail "Невозможно проверить путь пакетов окружения"
    [[ $purelib == "$root/$venv/"* ]] || fail "Пакеты Python вне выбранного окружения"
    for path in "$root/$venv" "$root/$venv/bin" "$purelib"; do
        "${runtime[@]}" test -w "$path" || fail "Окружение должно быть доступно для записи пользователю служб; исправьте права вручную"
    done
fi
# Те же четыре системных файла, которые регистрирует render_pdf().
# Ничего не устанавливаем через apt и не импортируем ещё не обновлённый
# ReportLab. При --check от другого пользователя смотрим наличие, а
# фактический запуск обязательно проверит доступ от пользователя служб.
font_check='import os; from pathlib import Path; root=Path("/usr/share/fonts/truetype/dejavu"); names=("DejaVuSans.ttf","DejaVuSans-Bold.ttf","DejaVuSans-Oblique.ttf","DejaVuSans-BoldOblique.ttf"); raise SystemExit(0 if all((root/n).is_file() and os.access(root/n,os.R_OK) for n in names) else 1)'
if $runtime_unavailable; then
    "$python" -c "$font_check" >/dev/null 2>&1 || fail "Не найдены доступные шрифты DejaVu Sans; установите fonts-dejavu-core fonts-dejavu-extra"
else
    "${runtime_env[@]}" "$python" -c "$font_check" >/dev/null 2>&1 ||
        fail "Шрифты DejaVu Sans недоступны пользователю служб; установите fonts-dejavu-core fonts-dejavu-extra и проверьте права"
fi
operator_home=$(getent passwd "$(id -un)" | cut -d: -f6)
[[ -n $operator_home ]] || fail "Нет домашнего каталога оператора"
backup_path=/usr/bin:/bin
if [[ -n $pg_bin ]]; then
    [[ $pg_bin == /* ]] || fail "--pg-bin должен быть абсолютным путём"
    pg_bin=$(realpath -e -- "$pg_bin") || fail "Каталог PostgreSQL-клиентов не найден"
    [[ -d $pg_bin && -x $pg_bin/pg_dump && -x $pg_bin/pg_restore ]] ||
        fail "Не найдены pg_dump и pg_restore в --pg-bin"
    backup_path=$pg_bin:$backup_path
fi
operator_python=(env -i PATH="$backup_path" LANG=C.UTF-8 HOME="$operator_home" "$python" -B "$helper")
require_stopped() {
    for unit in "${services[@]}"; do
        [[ $(systemctl show --property=ActiveState --value "$unit") == inactive ]] ||
            fail "Сначала остановите $unit для согласованной резервной копии"
    done
}
if $check_only; then
    run_step "Проверить совместимость PostgreSQL-клиентов" "${operator_python[@]}" clients "$root"
    phase='предварительная проверка завершена, службы не изменены'
    exit 0
fi

if [[ -n $create_dir ]]; then
    require_stopped
    phase=backup
    run_step "Создать новую согласованную копию с паспортом" "${operator_python[@]}" create "$root" "$create_dir" --service-prefix "$prefix"
    require_stopped
    phase='новая резервная копия создана; проверьте восстановление отдельно'
    exit 0
fi
backup_input=$backup_dir
backup_dir=$(realpath -e -- "$backup_input") || fail "Каталог резервной копии не найден"
[[ $(realpath -ms -- "$backup_input") == "$backup_dir" ]] ||
    fail "Каталог резервной копии не должен проходить через символическую ссылку"
[[ $backup_dir != "$root" && $backup_dir != "$root/"* ]] || fail "Копия должна храниться вне проекта"
require_stopped
run_step "Проверить совместимость PostgreSQL-клиентов" "${operator_python[@]}" clients "$root"
verify_args=(verify "$root" "$backup_dir" --service-prefix "$prefix")
if $resume; then verify_args+=(--resume); fi
identity=$("${operator_python[@]}" "${verify_args[@]}" 2>/dev/null) ||
    fail "Паспорт, возраст, контрольные суммы резервной копии или идентичность базы PostgreSQL не прошли проверку"
read -r source_commit source_revision passport_digest current_revision extra <<< "$identity"
[[ -z $extra && $source_commit =~ ^[0-9a-f]{40}$ && $source_revision =~ ^[A-Za-z0-9_]{1,64}$ && $passport_digest =~ ^[0-9a-f]{64}$ ]] ||
    fail "Некорректный паспорт"
[[ $current_revision =~ ^[A-Za-z0-9_]{1,64}$ ]] || fail "Некорректная текущая ревизия"
if $resume; then
    [[ $saved_source == "$source_commit" && $saved_revision == "$source_revision"
        && $saved_target == "$target" && $saved_digest == "$passport_digest" ]] ||
        fail "Продолжение возможно только с исходным паспортом и целевым SHA"
    [[ $old == "$source_commit" || $old == "$target" ]] || fail "Checkout не соответствует прерванному обновлению"
    [[ $current_revision == "$expected_revision" ]] || fail "Текущая ревизия отличается от проверенной оператором"
    log "Продолжение ранее прерванного обновления: ревизия $current_revision"
else
    [[ ! -e $resume_file ]] || fail "Есть прерванное обновление. Проверьте состояние БД и используйте явный --resume"
    [[ $source_commit == "$old" && $source_revision == "$current_revision" ]] ||
        fail "Паспорт копии не соответствует исходному Git SHA и ревизии Alembic"
fi
log "Паспорт и структура копии проверены; полноценное восстановление проверяется отдельно"
phase=stopping
for unit in "${services[@]}"; do
    run_step "Остановить $unit" "${systemctl_cmd[@]}" stop "$unit"
done
for unit in "${services[@]}"; do
    [[ $(systemctl show --property=ActiveState --value "$unit") == inactive ]] || fail "$unit не остановлена"
done

# Запись создаётся только после подтверждённой остановки и проверки копии.
# Не содержит путей и реквизитов, не выполняется как shell.
if ! $resume; then
    (set -o noclobber; printf '%s %s %s %s\n' "$source_commit" "$source_revision" "$target" "$passport_digest" > "$resume_file") ||
        fail "Не удалось сохранить запись для безопасного продолжения"
fi
phase=updating
# Только checkout публичного отслеживаемого кода: при запуске от root
# не создаём новые исходники mode0600, недоступные service user.
# .env, медиа, архивы, журнал и lock не затрагиваются Git.
merge_code() (
    umask 022
    git merge --ff-only "$1"
)
run_step "Обновить код fast-forward" merge_code "$target"
[[ $(git rev-parse --verify HEAD) == "$target" ]] || fail "Фактический HEAD не совпал с целевым"
for path in requirements.txt setting.py alembic.ini; do
    "${runtime[@]}" test -r "$root/$path" || fail "Отслеживаемые файлы проекта недоступны пользователю служб"
done
run_step "Установить зависимости" "${runtime_env[@]}" "$python" -m pip install --disable-pip-version-check -r requirements.txt
run_step "Проверить зависимости" "${runtime_env[@]}" "$python" -m pip check
# Не выполняем downgrade, очистку Redis, пересоздание окружения и не
# запускаем сервисы, если миграция завершилась ошибкой.
phase=migrating
run_step "Повторно сверить целевую базу после смены кода" "${operator_python[@]}" database "$root" "$backup_dir" \
    --passport-digest "$passport_digest" --expected-revision "$current_revision"
run_step "Alembic upgrade head" "${runtime_env[@]}" "$python" -m alembic upgrade head
run_step "Текущая ревизия Alembic" "${runtime_env[@]}" "$python" -m alembic current

phase=starting
run_step "Запустить $web" "${systemctl_cmd[@]}" start "$web"
systemctl is-active --quiet "$web" || fail "$web не активна после запуска"
run_step "Проверить локальную готовность веб-приложения" "${operator_python[@]}" ready "$root" "$readiness_port"
for unit in "$worker" "$beat"; do
    run_step "Запустить $unit" "${systemctl_cmd[@]}" start "$unit"
    systemctl is-active --quiet "$unit" || fail "$unit не активна после запуска"
done
for unit in "${services[@]}"; do
    systemctl is-active --quiet "$unit" || fail "$unit не активна после запуска всех служб"
done
rm -- "$resume_file"
phase="обновление завершено; HEAD $target"
log "Проверьте вход в админку, публичные страницы и журнал служб."
