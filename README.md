# The Church CMS

## Система церковной генеалогии и исторических материалов

**The Church CMS** — веб-приложение на Flask для публикации и редакционной обработки материалов по церковной истории и генеалогии. Проект используется как именной и тематический указатель персон, храмов и связанных исторических материалов, в том числе упоминаемых в «Воронежских епархиальных ведомостях».

README актуализирован 15.12.2026 по состоянию ветки `fix/historical-graph-integrity` (PR #67, аудит #66). Изменения этого PR ещё не считаются развёрнутыми в production. Формальной SemVer-нумерации пока нет; для конкретной установки проверяйте её Git-коммит и текущую ревизию Alembic.

## Что уже умеет система

### Публичная часть

- главная страница с последними материалами и календарём поминовений;
- древовидный каталог разделов;
- страницы статей с canonical URL и SEO-метаданными;
- алфавитный указатель;
- полнотекстовый поиск Whoosh с морфологией, частичными совпадениями и подсказками; структурированный поиск по историческим сущностям, месту, периоду и типу события, в том числе разбор исследовательского вопроса;
- паспорта материалов: обычная статья, персона или храм;
- структурированные сведения о персонах и храмах: альтернативные имена, даты жизни, церковный сан, светское имя, местоположение, годы основания/закрытия и текущее состояние;
- переиспользуемые библиографические и архивные источники, цитаты статей и событий;
- самостоятельные карточки персон, храмов и мест, хронология событий, входящие и исходящие исторические связи с подтверждающими опубликованными материалами;
- историческая карта храмов и мест с координатами и точностью геопривязки;
- связи между материалами: «служил в», «связан с», «родственник», «упоминается вместе», «посвящён», «находится в»;
- связанные материалы и рекомендации;
- sitemap, robots.txt, canonical redirect и защита от дублей www/non-www;
- сбор обезличенной статистики просмотров для административной аналитики.

### Административная часть

- единая адаптивная админ-панель;
- роли `admin`, `editor` и `researcher`;
- управление пользователями и профилями;
- управление разделами;
- создание, редактирование, публикация и soft-delete статей;
- редактор Quill;
- редакционная проверка извлечённых из текста предложений по паспортам, событиям и связям;
- управление геопривязкой исторических сущностей;
- теги, дата и тип поминовения;
- загрузка превью и автоматическая генерация обложки при сохранении без валидного изображения (в том числе черновика и после удаления прежней обложки);
- многовкладочный редактор с отдельным состоянием каждой вкладки;
- автосохранение черновиков в Redis;
- восстановление автосохранённого черновика после перезагрузки/обрыва;
- защита от тихого перезаписывания статьи из старой вкладки;
- предупреждение, если статья открыта в другой вкладке того же пользователя или у другого редактора;
- live-state активных редакторов;
- постоянный журнал административных действий;
- история версий статей;
- сравнение выбранной версии с текущим состоянием или другой версией;
- безопасное восстановление старой версии с предварительным сохранением текущего состояния;
- аналитика просмотров, устройств, активности и качества контента;
- переиндексация поиска из админки;
- автоматическое обучение модели рекомендаций через Celery Beat/Worker.

## Основные компоненты

- Python 3.12 — версия, на которой работает CI;
- Flask 2.3;
- SQLAlchemy 2;
- PostgreSQL;
- Redis;
- Celery Worker + Celery Beat;
- Whoosh для полнотекстового поиска;
- scikit-learn для рекомендаций;
- Alembic для миграций;
- Pydantic для неизменяемых снимков публичных данных в кеше;
- Gunicorn для production WSGI;
- Nginx или reverse proxy хостинга перед Gunicorn.

## Структура данных, которую важно понимать

Статья (`Article`) остаётся публикационным слоем; её паспорт (`ArticleProfile`) содержит утверждения конкретной публикации. Независимую идентичность задаёт `HistoricalEntity` с типами `person`, `church`, `place`. Паспорт `temple` соответствует сущности `church`. Несколько паспортов могут ссылаться на одну сущность.

| Модель | Назначение |
|---|---|
| `HistoricalEntity` | Каноническое имя, slug, основная статья, связанные паспорта |
| `ResearchSource`, `ArticleCitation` | Переиспользуемый источник и конкретная ссылка на страницы, цитату или примечание |
| `HistoricalEvent`, `HistoricalEventParticipant`, `EventCitation` | Событие, участники, место, точная или приблизительная дата/период и доказательства |
| `ArticleRelation`, `HistoricalRelation`, `HistoricalRelationEvidence` | Направленная связь статей, нормализованная связь сущностей и подтверждающая публикация |
| `HistoricalEntityGeography` | Координаты храма или места, подпись и точность |
| `ResearchSuggestion` | Предложения извлечения исторических данных с доказательным текстом и статусом проверки |
| `ArticleRevision`, `ContentCacheVersion` | Снимки редакций и транзакционное поколение публичного кеша |

Модели находятся в [components/models](components/models), бизнес-логика — в [services](services), маршруты — в [views](views), миграции — в [alembic/versions](alembic/versions). История версий и аудит действий хранятся в PostgreSQL.

Публичные данные кешируются как валидируемый JSON, а не ORM-объекты. Поколение кеша меняется в той же транзакции, что и изменение контента; rollback оставляет прежнее поколение. При недоступности Redis публичное чтение может перейти к БД. Redis также обслуживает автосохранение, присутствие редакторов и Celery; потеря Redis может привести к потере несохранённых черновиков.

Файлы превью и аватаров хранятся на локальном диске. PostgreSQL и пользовательские файлы требуют резервирования; Whoosh и модель рекомендаций являются производными и могут быть пересозданы.

---

# Установка на обычный Linux-сервер

Ниже — обычный production-вариант для VPS/выделенного сервера без контейнеров. Пример ориентирован на Ubuntu 24.04 и Python 3.12.

## 1. Системные пакеты

```bash
sudo apt update
sudo apt install -y \
  python3.12 python3.12-venv \
  git postgresql redis-server nginx libmagic1 fonts-dejavu-core fonts-dejavu-extra

sudo systemctl enable --now postgresql
sudo systemctl enable --now redis-server
```

Проверьте Redis:

```bash
redis-cli ping
# PONG
```

## 2. Получение проекта

Пример пути приложения:

```bash
sudo mkdir -p /var/www/vrn-history
sudo chown "$USER":"$USER" /var/www/vrn-history

git clone https://github.com/cyrox007/vrn-history.git /var/www/vrn-history
cd /var/www/vrn-history
```

Для приватного репозитория используйте обычный SSH deploy key или другой разрешённый Git-доступ вашего сервера.

## 3. Python-окружение

```bash
cd /var/www/vrn-history
python3.12 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

## 4. PostgreSQL

Откройте psql:

```bash
sudo -u postgres psql
```

Создайте отдельного пользователя и БД:

```sql
CREATE USER vrn_history WITH PASSWORD 'CHANGE_ME_TO_A_STRONG_PASSWORD';
CREATE DATABASE vrn_history OWNER vrn_history;
\q
```

Не используйте примерный пароль в production.

## 5. Настройка `.env`

В репозитории уже есть актуальный шаблон:

```bash
cd /var/www/vrn-history
cp default.env .env
```

Сгенерировать `SECRET_KEY` можно так:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Минимальный production-набор:

```env
DEBUG=False
SECRET_KEY=PASTE_A_RANDOM_SECRET_HERE

ADMIN_ROUTE_PREFIX=/x321/dashboard
REGISTRATION_ENABLED=False

PUBLIC_BASE_URL=https://example.org
CANONICAL_HOST_REDIRECT_ENABLED=True
SESSION_COOKIE_SECURE=True

DB_HOST=localhost
DB_PORT=5432
DB_NAME=vrn_history
DB_USER=vrn_history
DB_PASSWORD=CHANGE_ME_TO_A_STRONG_PASSWORD

REDIS_URL=redis://localhost:6379/0
CACHE_TYPE=RedisCache
CACHE_KEY_PREFIX=vrn-history:
CONTENT_CACHE_ENABLED=True
CONTENT_CACHE_TIMEOUT=300
CACHE_SOCKET_TIMEOUT=0.5
CELERY_QUEUE_NAME=vrn-history.celery
CELERY_REDIS_KEY_PREFIX=vrn-history:celery:

UPLOAD_FOLDER=/var/www/vrn-history/static/uploads/previews
AVATARS_FOLDER=/var/www/vrn-history/static/uploads/us_avatars
LOG_LEVEL=INFO
LOG_FILE=/var/www/vrn-history/logs/app.log
```

В production `PUBLIC_BASE_URL` должен быть HTTPS origin без пути, например `https://genealogiya-i-cerkov.ru`.

`ADMIN_ROUTE_PREFIX` определяет адрес всей админки. При значении `/x321/dashboard` форма входа будет находиться по адресу:

```text
https://example.org/x321/dashboard/login
```

## 6. Рабочие директории и права

```bash
cd /var/www/vrn-history
mkdir -p \
  logs \
  data \
  search/index \
  static/uploads/previews \
  static/uploads/us_avatars

sudo chown -R www-data:www-data \
  logs data search static/uploads
sudo chown www-data:www-data .env
sudo chmod 600 .env
```

Код может оставаться доступным только на чтение для `www-data`; запись необходима как минимум в каталоги загрузок, `data`, `search` и `logs`.

## 7. Миграции

Alembic уже настроен в репозитории. `alembic init` выполнять **не нужно**.

```bash
cd /var/www/vrn-history
sudo -u www-data ./venv/bin/python -m alembic upgrade head
sudo -u www-data ./venv/bin/python -m alembic current
```

Эту команду необходимо выполнять после обновлений, содержащих новые миграции.

## 8. Создание первого администратора

Новые самостоятельно зарегистрированные пользователи по умолчанию получают роль `editor`, а регистрация в production обычно выключена.

Для прежних аккаунтов без явно назначенной роли перед переключением версии выполните [проверку и нормализацию U01.1](docs/USER_ROLES.md) на восстановленной копии. Отсутствующая или неизвестная роль не предоставляет доступ.

Для чистой установки первого администратора можно создать напрямую через модель приложения:

```bash
cd /var/www/vrn-history
sudo -u www-data ./venv/bin/python - <<'PY'
from getpass import getpass

from components.models.user import User
from database import SessionFactory

username = input("Admin username: ").strip()
email = input("Admin email: ").strip()
password = getpass("Admin password: ")

if not username or not email or not password:
    raise SystemExit("Username, email and password are required")

session = SessionFactory()
try:
    user = User.create_user(session, username, email, password, role="admin")
    session.commit()
    print(f"Created admin #{user.id}: {user.username}")
finally:
    session.close()
PY
```

После этого оставьте `REGISTRATION_ENABLED=False`, если открытая регистрация исследователей не нужна.

## 9. Быстрая проверка перед production-запуском

```bash
cd /var/www/vrn-history
source venv/bin/activate
python -m compileall -q app.py celery_app.py database.py setting.py components services tasks utils schemas views alembic
DEBUG=true SECRET_KEY=ci-only-secret-key-not-for-production CACHE_TYPE=SimpleCache CONTENT_CACHE_ENABLED=false python -m unittest discover -s tests -p 'test_*.py' -v
```

Запускайте тесты в отдельном окружении, не с production-базой. Для краткой ручной проверки можно временно запустить:

```bash
sudo -u www-data env DEBUG=True SESSION_COOKIE_SECURE=False CANONICAL_HOST_REDIRECT_ENABLED=False ./venv/bin/python run_server.py
```

`run_server.py` использует встроенный Flask-сервер на порту 8080 с debug-режимом и bind 0.0.0.0. Запускайте его только в изолированном окружении, недоступном из Интернета; не на публичном production-сервере. Production запускается через Gunicorn.

## 10. Gunicorn + systemd

### Web-приложение

Создайте `/etc/systemd/system/vrn-history.service`:

```ini
[Unit]
Description=Church Genealogy Flask Application
After=network.target postgresql.service redis-server.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/vrn-history
EnvironmentFile=/var/www/vrn-history/.env
ExecStart=/var/www/vrn-history/venv/bin/gunicorn \
  --env SCIENTIFIC_EXPORT_ROLE=web \
  --worker-class sync --threads 1 --workers 4 \
  --timeout 60 \
  --bind 127.0.0.1:8000 \
  run_server:app
Restart=always
RestartSec=5
UMask=0027

[Install]
WantedBy=multi-user.target
```

### Celery Worker

`/etc/systemd/system/vrn-history-celery.service`:

```ini
[Unit]
Description=Church Genealogy Celery Worker
After=network.target redis-server.service postgresql.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/vrn-history
EnvironmentFile=/var/www/vrn-history/.env
ExecStart=/var/www/vrn-history/venv/bin/celery -A celery_app worker --loglevel=info
Restart=always
RestartSec=5
UMask=0027

[Install]
WantedBy=multi-user.target
```

### Celery Beat

`/etc/systemd/system/vrn-history-celery-beat.service`:

```ini
[Unit]
Description=Church Genealogy Celery Beat
After=network.target redis-server.service postgresql.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/vrn-history
EnvironmentFile=/var/www/vrn-history/.env
ExecStart=/var/www/vrn-history/venv/bin/celery -A celery_app beat --loglevel=info
Restart=always
RestartSec=5
UMask=0027

[Install]
WantedBy=multi-user.target
```

Активируйте сервисы:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now vrn-history
sudo systemctl enable --now vrn-history-celery
sudo systemctl enable --now vrn-history-celery-beat

sudo systemctl status vrn-history
sudo systemctl status vrn-history-celery
sudo systemctl status vrn-history-celery-beat
```

Логи:

```bash
journalctl -u vrn-history -f
journalctl -u vrn-history-celery -f
journalctl -u vrn-history-celery-beat -f
```

## 11. Nginx

Пример `/etc/nginx/sites-available/vrn-history`:

```nginx
server {
    listen 80;
    server_name example.org www.example.org;

    client_max_body_size 8m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Включите сайт:

```bash
sudo ln -s /etc/nginx/sites-available/vrn-history /etc/nginx/sites-enabled/vrn-history
sudo nginx -t
sudo systemctl reload nginx
```

После этого настройте HTTPS обычными средствами сервера/хостинга и оставьте в `.env`:

```env
PUBLIC_BASE_URL=https://example.org
SESSION_COOKIE_SECURE=True
CANONICAL_HOST_REDIRECT_ENABLED=True
```

---

# Запуск на обычном Python-хостинге/PaaS

Подойдёт хостинг, который позволяет запускать Python 3.12 web-процесс, PostgreSQL, Redis и отдельные background processes.

Типовая конфигурация:

**Build command**

```bash
python -m pip install --upgrade pip setuptools wheel && pip install -r requirements.txt
```

**Release/migration command**

```bash
alembic upgrade head
```

**Web command**

```bash
gunicorn --workers 3 --timeout 60 --bind 0.0.0.0:${PORT:-8000} run_server:app
```

**Worker command**

```bash
celery -A celery_app worker --loglevel=info
```

**Scheduler command**

```bash
celery -A celery_app beat --loglevel=info
```

На хостинге необходимо задать переменные из `default.env`: `SECRET_KEY`, `PUBLIC_BASE_URL`, параметры PostgreSQL, `REDIS_URL` и production security settings.

Постоянный диск особенно важен для:

```text
static/uploads/previews
static/uploads/us_avatars
```

`search/index` можно восстановить переиндексацией, а `data/recommendation_model.joblib` — повторным обучением Celery, но при наличии общего постоянного диска web и Celery должны видеть один и тот же каталог приложения.

---

# Как обновлять уже работающий сервер

Версионируемый `update.sh` выполняет проверяемое fast-forward обновление после согласованной резервной копии при остановленных службах. [Пошаговое использование, логирование и безопасное восстановление](docs/SERVER_UPDATE.md). Ниже также приведена ручная процедура резервирования.

Для полного выпуска А01.1–А01.5 используйте [единый порядок внедрения](docs/SCIENTIFIC_APPARATUS_ROLLOUT.md): отдельный пул тяжёлых выгрузок, проверка восстановленной копии, пилот и откат. Не запускайте пакетный перенос автоматически при обновлении.

Для выпуска с научным экспортом на Linux нужны шрифты `fonts-dejavu-core fonts-dejavu-extra`; новые Python-зависимости устанавливаются обычным `pip install -r requirements.txt`. LibreOffice и Poppler нужны только в CI для проверки файлов, не в работающем веб-приложении. [Форматы, ограничения и диагностика](docs/SCIENTIFIC_EXPORT.md).

Сначала проверьте текущий коммит и целевую ветку; развёртывайте только согласованную версию. На время согласованного снимка и миграций остановите web, worker и beat, чтобы исключить конкурентные записи. Храните резервные копии вне каталога приложения с ограниченным доступом и копией на отдельном носителе.

Пример из каталога приложения (для стандартных путей из инструкции выше):

```bash
umask 077
backup="$HOME/vrn-history-backups/$(date +%F-%H%M)"
mkdir -p "$backup"
sudo systemctl stop vrn-history vrn-history-celery vrn-history-celery-beat
pg_dump -Fc -h localhost -U vrn_history -d vrn_history > "$backup/database.dump"
sudo tar -czf - .env static/uploads/previews static/uploads/us_avatars > "$backup/files.tar.gz"
pg_restore --list "$backup/database.dump" > "$backup/database.list"
tar -tzf "$backup/files.tar.gz" > "$backup/files.list"
```

Если настроены другие `UPLOAD_FOLDER` / `AVATARS_FOLDER`, архивируйте именно эти пути. Проверяйте коды завершения каждой команды: при ошибке резервирования не переходите к миграциям. Архив содержит секреты из .env; не публикуйте его и храните зашифрованную внешнюю копию. При необходимости сохранить несохранённые Redis-черновики согласуйте это отдельно; приведённый снимок их не включает.

```bash
cd /var/www/vrn-history
git pull --ff-only
source venv/bin/activate
python -m pip install -r requirements.txt
sudo -u www-data ./venv/bin/python -m alembic upgrade head
sudo -u www-data ./venv/bin/python -m alembic current
sudo chown -R www-data:www-data logs data search static/uploads
sudo systemctl start vrn-history vrn-history-celery vrn-history-celery-beat
```

Если миграция завершилась ошибкой, не запускайте новую версию до выяснения причины. Для восстановления сначала проверьте резервную копию на отдельной пустой тестовой БД, например `pg_restore --exit-on-error -h localhost -U vrn_history -d vrn_history_restore /path/to/database.dump`; БД должна быть заранее создана, а пользователь иметь нужные права. Файлы извлекайте в отдельный каталог для проверки. При реальном откате согласованно восстанавливайте БД, медиа, конфигурацию и соответствующий коммит, а не только код. Не восстанавливайте production поверх работающего приложения.

После обновления проверьте статус сервисов, вход и CSRF формы, публикацию/сохранение тестового черновика, публичную статью, карточку сущности, карту и поиск. После перехода на новый формат Whoosh выполните штатную переиндексацию в админке либо дождитесь первой фоновой сверки; старые документы без отпечатка до неё могут не попадать в подсказки.

---

# Как пользоваться системой

## Вход и роли

Админка находится по `ADMIN_ROUTE_PREFIX`. По умолчанию:

```text
/x321/dashboard/login
```

`admin` имеет доступ к административным операциям, управлению пользователями и системным функциям. `editor` предназначен для повседневной редакторской работы. `researcher` имеет только [личный кабинет и отправку предложений на рассмотрение](docs/RESEARCH_WORKSPACE.md), без доступа к публикации и админ-панели.

Самостоятельная регистрация контролируется `REGISTRATION_ENABLED` и в production рекомендуется выключенной.

## Разделы

Сначала создайте структуру каталога в разделе управления категориями. Категории могут иметь родительские разделы и формируют публичную навигацию.

Не меняйте существующий slug без причины: он участвует в URL и SEO. Приложение умеет перенаправлять старые/неправильные публичные URL статьи на канонический адрес, но стабильные slug всё равно предпочтительнее.

## Создание статьи

В редакторе статьи обычно заполняются:

1. заголовок и slug;
2. основной текст;
3. раздел;
4. статус публикации;
5. дата/тип поминовения, если применимо;
6. теги;
7. превью;
8. структурированный паспорт;
9. источники;
10. связи с другими материалами.

Для паспорта выберите тип:

- `Обычная статья` — материал без специальной карточки персоны/храма;
- `Персона` — имя, варианты имени, даты жизни, сан, светское имя и т. п.;
- `Храм` — местоположение, годы основания/закрытия, текущее состояние и т. п.

Источники лучше заполнять структурированно: название, издание, год, номер, страницы, архивный шифр, URL и примечание. Это важнее свободного упоминания источника внутри текста, потому что структурированные данные можно будет использовать в поиске, экспорте и исследовательских инструментах.

Связь статей хранится направленно; обратная запись автоматически не создаётся. Нормализованный граф показывает входящие и исходящие связи сущностей, подтверждённые опубликованными материалами. Смена привязки паспорта пересчитывает граф при сохранении; черновики не должны становиться публичным подтверждением.

## Исследовательские данные

Паспорта персон и храмов привязываются к историческим сущностям. Указывайте источники и конкретные страницы: одна публикация или архивная единица может использоваться в нескольких цитатах. Хронология использует структурированные события, участников и даты с различной точностью, а не произвольный текст.

Публичные маршруты: `/people/<entity_slug>`, `/churches/<entity_slug>`, `/places/<entity_slug>`, `/map`. Карточки показывают опубликованные материалы, события и исторические связи. Карта отображает геопривязанные храмы и места с опубликованными подтверждениями. В админке геопривязка доступна по `<ADMIN_ROUTE_PREFIX>/settings/historical-map`.

Редактор может обновлять предложения по статье и принимать или отклонять их через штатный интерфейс. Извлечение использует правила для существующего текста, а не OCR сканов. Подтверждение редактора обязательно; предложение само по себе не является установленным фактом.

## Автосохранение и несколько вкладок

Редактор периодически сохраняет черновик в Redis. Для каждой вкладки используется собственный draft token, поэтому две вкладки одной статьи не должны перетирать автосохранение друг друга.

Если одна вкладка или другой редактор уже сохранил более новую версию статьи, старая вкладка не сможет тихо перезаписать её. Система остановит сохранение и предложит обновить/сравнить состояние.

Закрытие вкладки с несохранёнными изменениями сопровождается предупреждением браузера. При logout live-state очищается, но восстанавливаемый черновик не удаляется только из-за выхода пользователя.

## Совместная работа

Админка показывает активных редакторов и материалы, которые у них открыты. Если та же статья открыта у вас в другой вкладке или у другого пользователя, редактор показывает предупреждение.

Presence носит оперативный характер и хранится в Redis. Это не журнал действий. Постоянные действия пользователей фиксируются отдельно в PostgreSQL.

## История версий

У существующей статьи доступна кнопка **«История версий»**.

История позволяет:

- увидеть сохранённые состояния;
- увидеть автора и время версии;
- сравнить версию с текущим состоянием;
- сравнить две версии;
- посмотреть изменения полей и текста;
- восстановить старую версию.

При восстановлении новая версия не уничтожает более свежую историю. Перед rollback текущее состояние записывается как отдельная `pre_restore`-ревизия, после чего восстановленное состояние становится новой `restore`-ревизией.

Если историческая версия ссылается на уже удалённый раздел или конфликтующий slug, восстановление безопасно остановится. Если старый файл превью отсутствует или повреждён, при восстановлении создаётся автоматическая обложка. При невозможности генерации сохраняется предыдущая валидная обложка либо статья сохраняется без неё с предупреждением. Исторические файлы и записи не удаляются.

## Журнал действий

В журнале действий можно отслеживать существенные административные операции: вход/выход, изменения материалов, категорий, пользователей, переиндексацию и восстановление версий.

Heartbeat live-state и периодическое автосохранение не записываются как постоянные действия, чтобы не засорять журнал.

## Поиск

Whoosh индексирует опубликованные статьи; используется морфологическая нормализация и n-gram для неполных слов. Структурированный поиск по адресу `/search` принимает `q`, `kind`, `event_type`, `place`, `year_from`, `year_to` и исследовательский вопрос `question`. Подсказки: `/search/suggest?q=...`. Фильтры периода, места и события учитывают опубликованные подтверждения; разбор вопроса основан на правилах, а не на внешней LLM.

Изменения публикации синхронизируются с индексом после commit. Celery Beat каждые 10 минут запускает `search.reconcile_index`, который сравнивает ID и отпечатки индексируемых полей и обновляет устаревшие документы. Администратор может вручную инициировать переиндексацию через `<ADMIN_ROUTE_PREFIX>/settings/reindex`. Индекс производен от PostgreSQL. Web и worker должны видеть один и тот же `SEARCH_INDEX_DIR` (по умолчанию `search/index`).

## Рекомендации

Celery Beat каждые шесть часов ставит задачу `tasks.recommendations.retrain_recommendation_model`. Worker обучает модель только по опубликованным материалам и атомарно заменяет файл `data/recommendation_model.joblib`.

Web-процессы только читают готовую модель и не обучают её в HTTP-запросе. Если модели нет, она повреждена или статья ещё не попала в модель, используется fallback-подбор опубликованных материалов из БД.

## Аналитика и качество контента

Главная админки показывает просмотры и редакторские показатели: статистику за период, устройства, активность по времени, популярные материалы, engagement и проблемные статьи/показатели качества.

---

# Обслуживание

Celery использует собственную очередь и префикс Redis: `CELERY_QUEUE_NAME`, `CELERY_REDIS_KEY_PREFIX`. У web, worker и beat должны совпадать настройки БД, Redis и каталогов производных файлов; запускайте один beat. Не очищайте весь общий Redis для сброса кеша.

Доступны штатные скрипты. Сначала выполните пробный прогон без записи под пользователем приложения:

```bash
cd /var/www/vrn-history
sudo -u www-data ./venv/bin/python -m scripts.backfill_historical_relations --dry-run --limit 20
sudo -u www-data ./venv/bin/python -m scripts.backfill_research_suggestions --dry-run --limit 20
sudo -u www-data ./venv/bin/python -m scripts.repair_article_previews --dry-run --limit 20
```

Для `backfill_research_suggestions` режим без записи используется по умолчанию и в CLI, и в `run()`; запись требует явного `--apply` или `run(dry_run=False)`. Полная архивная обработка А02.4 с `--actor-id` описана в [docs/ARCHIVE_RESEARCH_REVIEW.md](docs/ARCHIVE_RESEARCH_REVIEW.md). Перед применением любого из скриптов сделайте резервную копию и изучите результат проверки. Все три скрипта поддерживают `--batch-size` и `--limit`; предложения и исправление превью также принимают `--article-id`. Не запускайте массовые операции без необходимости. Подробнее о SEO — [docs/SEO_INDEXING_AI.md](docs/SEO_INDEXING_AI.md). Электронный архив, классификация и безопасная пакетная загрузка закрытых сканов (`python -m scripts.import_archive_pages`, dry-run по умолчанию), самостоятельная публичность карточки, версии сканов, точные постраничные ссылки, лабораторный профиль A03.4 и регламент резервирования: [docs/ELECTRONIC_ARCHIVE.md](docs/ELECTRONIC_ARCHIVE.md).

# Тесты

В [CI](.github/workflows/ci.yml) используются Python 3.12 и два независимых задания. Быстрый набор работает с `SimpleCache` и отключённым публичным кешем; интеграционный — с реальными PostgreSQL 16 и Redis 7.

В отдельном тестовом окружении с установленными зависимостями:

```bash
python -m pip install coverage==7.6.12
export DEBUG=true SECRET_KEY=ci-only-secret-key-not-for-production
export CACHE_TYPE=SimpleCache CONTENT_CACHE_ENABLED=false
export DB_HOST=localhost DB_PORT=5432 DB_NAME=vrn_history_ci DB_USER=postgres DB_PASSWORD=postgres
python -m coverage run --branch \
  --source=app,celery_app,database,setting,components,services,tasks,utils,schemas,views \
  -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage report --show-missing --skip-covered --fail-under=84
```

Для целевого интеграционного прогона заранее поднимите отдельные PostgreSQL и Redis. Создайте пустую одноразовую БД `vrn_history_integration` и задайте тестовые реквизиты подключения; не используйте рабочую БД или Redis.

```bash
export RUN_SERVICE_INTEGRATION=1 DEBUG=true SECRET_KEY=ci-only-secret-key-not-for-production
export DB_HOST=localhost DB_PORT=5432 DB_NAME=vrn_history_integration DB_USER=postgres DB_PASSWORD=postgres
export REDIS_URL=redis://localhost:6379/0 CACHE_TYPE=RedisCache CONTENT_CACHE_ENABLED=true
python -m alembic upgrade head
PYTHONPATH=tests python -m unittest -v test_content_cache_regressions.ServiceIntegrationTests
```

Проверяются миграции на чистой БД, commit/rollback и поколение кеша, Redis JSON/TTL, повторное чтение, отказ Redis и транзакционный fallback при отсутствии таблицы поколений. Интеграционный класс пропускается без `RUN_SERVICE_INTEGRATION=1`. Порог branch coverage — 84% при измеренном baseline 85% на master в #58. Полный suite и интеграционные сценарии перед merge проверяются в CI.

---

# Направления дальнейшего развития (не реализовано в рамках аудита)

Исторические сущности, источники/цитаты, события, нормализованные связи, карта, структурированный поиск и редакционная проверка извлечённых предложений уже реализованы в текущем коде. Старый план, где эти подсистемы описывались как будущие, заменён описанием выше.

Из прежних продуктовых идей остаются направления дальнейшего исследования: архив сканов и OCR/import pipeline, расширенный редакционный workflow с рецензированием, сноски и библиографический экспорт, публичные дополнения с модерацией, экспорт и read-only API. Это идеи, а не подтверждённые задачи текущего аудита; их объём и приоритет требуют отдельного решения. Текущая очередь стабилизации — issue #66.

### Автоматические обложки для опубликованных статей без превью

При успешном сохранении новой/существующей статьи, черновика и восстановлении версии без валидной обложки используется штатный генератор WebP. Автосохранение Redis файлы не генерирует. Пользовательская обложка при обычном редактировании сохраняется; при сбое генерации отображается предупреждение и по возможности сохраняется предыдущая валидная обложка. Карточка «Без изображения» видна только при ненулевом количестве опубликованных статей без превью.

Пакетная процедура использует тот же генератор WebP, что и редактор. План включает только опубликованные статьи с пустым полем превью. Записи с указанным файлом, черновики и удалённые статьи пропускаются. Сначала проверьте процедуру на восстановленной копии базы и каталога изображений.

```bash
./venv/bin/python -m scripts.backfill_missing_previews dry-run covers-plan.jsonl
./venv/bin/python -m scripts.backfill_missing_previews apply covers-plan.jsonl covers-journal.jsonl
./venv/bin/python -m scripts.backfill_missing_previews restore covers-journal.jsonl
```

Запускайте под пользователем приложения, с его БД и каталогом превью. Для пробного плана используйте `--limit 20`, затем сформируйте полный план в новом файле. План и журнал привязаны к базе и каталогу. Храните их вместе с резервной копией. Журнал пишется до изменения записи, поэтому подходит и после частичного выполнения. Повторный запуск с новым журналом пропускает уже заполненные строки. Восстановление возвращает прежнее поле, если оно всё ещё указывает на сгенерированный файл. Файлы остаются на диске для отдельной очистки, чтобы откат не удалял медиа. Даты и текст статей сохраняются.

Генеалогическое древо: [типизированные родственные связи, научный порог, поиск, печать и GEDCOM](docs/GENEALOGY.md).

История приходов и состав причта по свидетельствам и выбранному году ([А05, #72: инструкция и научные ограничения](docs/PARISH_HISTORY.md)). Новые сведения вводятся через существующий научный редактор без пересохранения статей.

OCR печатных архивных страниц (первый закрытый срез): [регламент и ограничения](docs/ARCHIVE_OCR.md).

Энциклопедический словарь А07: [подтверждённые определения и точные словарные ссылки](docs/DICTIONARY.md).
Историческая география А08.1–2: [датированные сведения, границы, точные исторические карты и места служения](docs/HISTORICAL_GEOGRAPHY.md).
