# The Church CMS

## Система церковной генеалогии и исторических материалов

**The Church CMS** — веб-приложение на Flask для публикации и редакционной обработки материалов по церковной истории и генеалогии. Проект используется как именной и тематический указатель персон, храмов и связанных исторических материалов, в том числе упоминаемых в «Воронежских епархиальных ведомостях».

README актуализирован для состояния `master` после PR #30 от 14.09.2026. Формальной SemVer-нумерации у проекта пока нет, поэтому источником актуального состояния является ветка `master` и Alembic head.

## Что уже умеет система

### Публичная часть

- главная страница с последними материалами и календарём поминовений;
- древовидный каталог разделов;
- страницы статей с canonical URL и SEO-метаданными;
- алфавитный указатель;
- полнотекстовый поиск по заголовку и содержимому с нормализацией русских слов и поиском по частям слов;
- паспорта материалов: обычная статья, персона или храм;
- структурированные сведения о персонах и храмах: альтернативные имена, даты жизни, церковный сан, светское имя, местоположение, годы основания/закрытия и текущее состояние;
- библиографические и архивные источники;
- связи между материалами: «служил в», «связан с», «родственник», «упоминается вместе», «посвящён», «находится в»;
- связанные материалы и рекомендации;
- sitemap, robots.txt, canonical redirect и защита от дублей www/non-www;
- сбор обезличенной статистики просмотров для административной аналитики.

### Административная часть

- единая адаптивная админ-панель;
- роли `admin` и `editor`;
- управление пользователями и профилями;
- управление разделами;
- создание, редактирование, публикация и soft-delete статей;
- редактор Quill;
- теги, дата и тип поминовения;
- загрузка превью и генерация превью, если это предусмотрено формой;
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
- Gunicorn для production WSGI;
- Nginx или reverse proxy хостинга перед Gunicorn.

## Структура данных, которую важно понимать

Основной публичный объект сейчас — **статья**. У статьи может быть структурированный паспорт с типом `article`, `person` или `temple`, набор источников и исходящих связей с другими статьями. История версий хранит снимки редактируемого состояния статьи, включая теги, паспорт, источники и связи.

Redis используется для кэша, автосохранения, live-state редакторов и Celery. История версий и журнал действий хранятся постоянно в PostgreSQL.

Файлы превью и аватаров пока хранятся на локальном диске приложения, поэтому на обычном сервере им нужны права на запись, а на облачном хостинге — постоянный диск/volume.

---

# Установка на обычный Linux-сервер

Ниже — обычный production-вариант для VPS/выделенного сервера без контейнеров. Пример ориентирован на Ubuntu 24.04 и Python 3.12.

## 1. Системные пакеты

```bash
sudo apt update
sudo apt install -y \
  python3.12 python3.12-venv \
  git postgresql redis-server nginx libmagic1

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
source venv/bin/activate
alembic upgrade head
```

Эту команду необходимо выполнять после обновлений, содержащих новые миграции.

## 8. Создание первого администратора

Новые самостоятельно зарегистрированные пользователи по умолчанию получают роль `editor`, а регистрация в production обычно выключена. Для чистой установки первого администратора можно создать напрямую через модель приложения:

```bash
cd /var/www/vrn-history
source venv/bin/activate
python - <<'PY'
from getpass import getpass

from components.models.user import User, default_user_data
from database import SessionFactory

username = input("Admin username: ").strip()
email = input("Admin email: ").strip()
password = getpass("Admin password: ")

if not username or not email or not password:
    raise SystemExit("Username, email and password are required")

session = SessionFactory()
try:
    if User.get_by_username_or_email(session, username) or User.get_by_username_or_email(session, email):
        raise SystemExit("User with this username/email already exists")

    data = default_user_data()
    data["role"] = "admin"
    user = User(username=username, email=email, user_data=data)
    user.set_password(password)
    session.add(user)
    session.commit()
    print(f"Created admin #{user.id}: {user.username}")
finally:
    session.close()
PY
```

После этого оставьте `REGISTRATION_ENABLED=False`, если открытая регистрация редакторов не нужна.

## 9. Быстрая проверка перед production-запуском

```bash
cd /var/www/vrn-history
source venv/bin/activate
python -m compileall -q app.py celery_app.py database.py setting.py components services tasks utils schemas views alembic
python -m unittest discover -s tests -p 'test_*.py' -v
```

Для краткой ручной проверки можно временно запустить:

```bash
DEBUG=True SESSION_COOKIE_SECURE=False python run_server.py
```

`run_server.py` использует встроенный Flask-сервер и нужен только для разработки/проверки, не для постоянного production-запуска.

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
  --workers 4 \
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

Перед обновлением желательно сделать резервную копию PostgreSQL и загруженных файлов.

```bash
pg_dump -Fc -h localhost -U vrn_history vrn_history > backup-$(date +%F-%H%M).dump
```

Затем:

```bash
cd /var/www/vrn-history
git pull --ff-only
source venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
sudo chown -R www-data:www-data logs data search static/uploads
sudo systemctl restart vrn-history
sudo systemctl restart vrn-history-celery
sudo systemctl restart vrn-history-celery-beat
```

После обновления проверьте вход в админку, открытие публичной статьи, создание/сохранение тестового черновика и статус сервисов.

---

# Как пользоваться системой

## Вход и роли

Админка находится по `ADMIN_ROUTE_PREFIX`. По умолчанию:

```text
/x321/dashboard/login
```

`admin` имеет доступ к административным операциям, управлению пользователями и системным функциям. `editor` предназначен для повседневной редакторской работы.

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

Связь хранится как направленная связь текущей статьи с другой. Обратная связь автоматически не создаётся.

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

Если историческая версия ссылается на уже удалённый раздел или конфликтующий slug, восстановление безопасно остановится. Если старый файл превью физически отсутствует, статья восстанавливается без этого изображения с предупреждением.

## Журнал действий

В журнале действий можно отслеживать существенные административные операции: вход/выход, изменения материалов, категорий, пользователей, переиндексацию и восстановление версий.

Heartbeat live-state и периодическое автосохранение не записываются как постоянные действия, чтобы не засорять журнал.

## Поиск

Публичный поиск сейчас индексирует опубликованные материалы и ищет прежде всего по заголовку и тексту статьи. Используется морфологическая нормализация русского текста и n-gram поиск для неполных слов.

Если индекс повреждён/устарел, администратор может запустить переиндексацию. Сам индекс является производным от PostgreSQL и может быть пересоздан.

## Рекомендации

Celery Beat каждые шесть часов ставит задачу `tasks.recommendations.retrain_recommendation_model`. Worker обучает модель только по опубликованным материалам и атомарно заменяет файл `data/recommendation_model.joblib`.

Web-процессы только читают готовую модель и не обучают её в HTTP-запросе. Если модели нет, она повреждена или статья ещё не попала в модель, используется fallback-подбор опубликованных материалов из БД.

## Аналитика и качество контента

Главная админки показывает просмотры и редакторские показатели: статистику за период, устройства, активность по времени, популярные материалы, engagement и проблемные статьи/показатели качества.

---

# Тесты

Основной CI запускается на Python 3.12:

```bash
python -m coverage run --branch \
  --source=app,celery_app,database,setting,components,services,tasks,utils,schemas,views \
  -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage report --show-missing --skip-covered
```

Перед merge новых функций желательно прогонять полный suite, а не только тесты изменённого модуля.

---

# Направления дальнейшего развития

Ранее для проекта рассматривались: связи исторических сущностей, паспорта персон/храмов, источники, связанные материалы, расширенный поиск, карта, хронология, варианты имён, редакторские версии, автосохранение, OCR-импорт, помощник разметки, пользовательские дополнения, экспорт и API. Часть этого плана уже реализована: паспорта, источники, связи, автосохранение, многопользовательская работа, журнал действий и история версий.

С учётом текущего состояния приоритеты выглядят так.

### 1. Расширенный генеалогический поиск — следующий наиболее полезный шаг

Сейчас структурированные данные уже собираются, но Whoosh индексирует в основном заголовок и основной текст. Следующий логичный слой — сделать исследовательские поля полноценно доступными для поиска и фильтрации:

- альтернативные имена и светское имя;
- церковный сан;
- тип материала: персона/храм/статья;
- местоположение;
- даты жизни и годы существования храма;
- архивные шифры, издания и библиографические поля;
- категории и теги;
- типы связей;
- фильтры по периоду и типу сущности;
- фасеты и понятная выдача «почему найдено».

Это даст заметный пользовательский эффект без перестройки уже созданной модели данных.

### 2. Генеалогическая сеть и «связи истории»

Текущие `ArticleRelation` уже создают основу графа. Следующий уровень — отдельное представление сети связей:

- человек → храм → место → другой человек;
- родственники;
- совместные упоминания;
- служение в одном храме;
- переход от карточки к соседним сущностям без возвращения в каталог.

До отдельной графовой БД проект пока не дорос: сначала достаточно использовать существующие PostgreSQL-связи и строить граф на уровне приложения.

### 3. Хронология и историческая карта

Это сильное публичное направление, но ему сначала нужна нормализация данных.

Для карты потребуется отдельная модель мест/географических координат вместо одного свободного `location`. Для хронологии полезнее будет модель событий: рождение, смерть, рукоположение, назначение, строительство/закрытие храма и т. п.

После этого можно сделать:

- карту храмов и мест служения;
- фильтрацию по периоду;
- временную шкалу человека/храма;
- общую хронологию выбранного прихода, населённого пункта или периода.

### 4. Редакционный workflow

Техническая база уже есть: роли, live-state, журнал, ревизии и rollback. Поэтому можно относительно безопасно добавить полноценный цикл:

```text
черновик → на проверке → одобрено → опубликовано
```

Полезные дополнения:

- комментарии редактора/рецензента;
- назначение ответственного;
- чек-лист перед публикацией;
- блокирующие проверки источников/пустых обязательных полей;
- предпросмотр публичной страницы до публикации;
- массовые операции для редактора.

Если редакторов станет несколько, это направление поднимается в приоритете сразу после поиска.

### 5. OCR и импорт источников

Для массовой обработки выпусков «Воронежских епархиальных ведомостей» нужен отдельный импортный pipeline:

```text
скан/PDF → OCR → фрагменты → проверка редактором → статья/персона/храм → источник
```

Автоматизация здесь должна оставаться помощником: система может предложить имена, даты, храмы, связи и библиографию, но запись структурированных исторических фактов должна подтверждаться редактором и сохранять ссылку на источник/страницу.

### 6. Варианты имён как полноценная исследовательская сущность

Поле `alternate_names` уже есть, но пока это свободный текст. В дальнейшем имеет смысл хранить варианты имени структурированно:

- дореформенное написание;
- монашеское/мирское имя;
- сокращение;
- вариант OCR;
- источник варианта;
- период использования.

Это особенно важно для поиска и последующего выявления дублей персон.

### 7. Сноски, библиография и исследовательские инструменты

Следующий уровень качества публикации:

- сноски из текста на конкретный `ArticleSource`;
- автоматическая библиография;
- автооглавление длинных материалов;
- проверка «утверждение без источника» как редакторская подсказка;
- печатная версия статьи.

### 8. Пользовательские дополнения с модерацией

Публичный пользователь не должен напрямую редактировать исторические данные. Возможна форма «сообщить дополнение/ошибку» с обязательным источником, после чего предложение попадает в очередь редактора и принимается отдельной ревизией.

### 9. Экспорт и открытый API

Когда модель данных стабилизируется:

- печать/PDF;
- CSV для исследователей;
- JSON/машиночитаемая карточка;
- BibTeX/другой библиографический экспорт;
- read-only API для опубликованных сущностей и связей.

API стоит делать после расширенного поиска и нормализации сущностей, чтобы не зафиксировать наружу слишком раннюю схему.

## Рекомендуемая последовательность ближайших крупных работ

```text
1. Расширенный поиск по паспортам/источникам/связям
2. Генеалогическая сеть и нормализация вариантов имён
3. Модель мест + историческая карта
4. Модель событий + хронология
5. Редакционный workflow
6. OCR/import pipeline
7. Сноски/библиография
8. Пользовательские дополнения
9. Экспорт и API
```

Если основной приоритет проекта сместится от публичного исследования к работе команды редакторов, пункт «Редакционный workflow» следует поднять на 2-е место.
