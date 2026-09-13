# The Church CMS
## Система управления церковной генеалогией

**The Church CMS** - профессиональная система управления контентом для церковной генеалогии, предназначенная для создания и управления именным указателем храмов и персоналий, упоминаемых в "Воронежских епархиальных ведомостях".

## 🚀 Быстрый старт

### Автоматическая установка

Для быстрой установки используйте наш установщик:

```bash
# Скачайте установщик
wget https://example.com/church_cms_installer

# Запустите установку (требуются права администратора)
sudo ./church_cms_installer
```

Установщик автоматически выполнит:

* Проверку лицензии
* Загрузку последней версии CMS
* Установку всех зависимостей
* Настройку конфигурации
* Инициализацию базы данных
* Создание администратора
* Настройку системных сервисов

### Ручная установка

## 📋 Системные требования
* Python 3.8 или новее
* PostgreSQL 14+ или совместимая СУБД
* Redis 6.0+ (для Celery и кэширования)
* Память: минимум 2GB RAM
* Дисковое пространство: 1GB свободного места
* Операционная система: Linux (Ubuntu 20.04+, CentOS 8+)

## 🔧 Установка вручную
### 1. Установка и настройка Redis
``` bash
# Установка Redis
sudo apt update
sudo apt install redis-server

# Запуск Redis
sudo systemctl start redis
sudo systemctl enable redis

# Проверка статуса
sudo systemctl status redis

# Проверка работы
redis-cli ping
# Должен ответить: PONG
```
### 2. Подготовка среды
``` bash
# Создание директории проекта
sudo mkdir -p /var/www/project
sudo chown $USER:$USER /var/www/project
cd /var/www/project
```
### 3. Настройка виртуального окружения
``` bash 
# Создание виртуального окружения
python3 -m venv venv
source venv/bin/activate
```
### 4. Получение исходного кода
``` bash
# Клонирование репозитория (если используется Git)
git clone https://github.com/your-org/church-cms.git .
# ИЛИ распаковка архива
tar -xzf church-cms-latest.tar.gz
```
### 5. Установка зависимостей
``` bash 
pip install --upgrade pip
pip install -r requirements.txt
```
## 🗄️ Настройка базы данных
### PostgreSQL
``` bash 
# Создание базы данных и пользователя
sudo -u postgres psql -c "CREATE USER gen_user WITH PASSWORD 'password';"
sudo -u postgres psql -c "CREATE DATABASE project OWNER gen_user;"
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE project TO gen_user;"
```
### Настройка подключения
Создайте файл `.env` в корне проекта:
``` env
SITE_NAME="Церковная генеалогия"
SITE_DESCRIPTION="Именной указатель храмов и персоналий, упоминаемых в &quot;Воронежских епархиальных ведомостях&quot;"
SECRET_KEY=your_strong_secret_key_here

# База данных
DB_HOST=147.45.160.217
DB_PORT=5432
DB_NAME=name
DB_USER=user
DB_PASSWORD=password

# Redis для Celery
REDIS_URL=redis://localhost:6379/0

ADMIN_ROUTE_PREFIX=/prefix/dashboard

# Папка загрузки превью
UPLOAD_FOLDER=/var/www/project/static/uploads/previews

# Логирование
LOG_LEVEL=INFO
LOG_FILE=/var/www/project/logs/app.log
```
### 🗃️ Миграции базы данных
``` bash
# Инициализация
alembic init alembic

# Создание миграций (при изменениях в моделях)
alembic revision --message="Описание изменений" --autogenerate

# Применение миграций
alembic upgrade head
```
### 🚀 Запуск приложения
#### Режим разработки
``` bash 
# Активация виртуального окружения
source venv/bin/activate

# Запуск Flask приложения
export FLASK_APP=app
export FLASK_ENV=development
flask run
```
#### Альтернативные способы запуска
``` bash 
# Через Flask CLI
flask --app app --debug run

# Через Python скрипт
python run_server.py

# Production с Gunicorn
gunicorn -w 4 -b 0.0.0.0:8000 app:app
```
### 🔄 Запуск Celery Workers
#### Celery Worker (для выполнения фоновых задач)
``` bash
# Активация виртуального окружения
source venv/bin/activate

# Запуск Celery worker
celery -A celery_app worker --loglevel=info
```
#### Celery Beat (для периодических задач)
``` bash 
# Активация виртуального окружения
source /home/alex/projects/project/venv/bin/activate

# Запуск Celery beat (планировщик)
celery -A celery_app beat --loglevel=info
```
##### Одновременный запуск worker и beat (для разработки)
``` bash 
# Запуск в одном процессе (только для разработки)
celery -A celery_app worker --beat --loglevel=info
```

#### Модель рекомендаций

Celery Beat каждые шесть часов ставит задачу
`tasks.recommendations.retrain_recommendation_model`. Celery Worker обучает модель
на опубликованных статьях и атомарно заменяет `data/recommendation_model.joblib`.
Gunicorn/Flask только читает готовый файл: каждый процесс замечает новую версию
при следующем запросе рекомендаций, перезапуск веб-сервиса для этого не нужен.

Если файла ещё нет, он повреждён или открытая статья пока не вошла в модель,
используется подбор опубликованных статей из БД, сначала из той же категории.
HTTP-запросы не запускают обучение и не сохраняют модель. При сбое обучения
предыдущий файл остаётся доступным до успешного выполнения фоновой задачи.
Worker и Gunicorn должны использовать одну директорию проекта; worker должен
иметь право записи в `data`, а Gunicorn — право чтения файла модели.

### 🔧 Настройка сервисов (для production)
#### Systemd сервисы (Linux)
1. Сервис основного приложения
Создайте файл `/etc/systemd/system/church-cms.service`:
``` ini
[Unit]
Description=The Church CMS Flask Application
After=network.target postgresql.service redis.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/project
Environment=PATH=/var/www/project/venv/bin
ExecStart=/var/www/project/venv/bin/gunicorn -w 4 -b 127.0.0.1:8000 app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
#### 2. Сервис Celery Worker
Создайте `/etc/systemd/system/church-cms-celery.service`:
``` ini
[Unit]
Description=The Church CMS Celery Worker
After=network.target postgresql.service redis.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/project
Environment=PATH=/var/www/project/venv/bin
ExecStart=/var/www/project/venv/bin/celery -A celery_app worker --loglevel=info
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
#### 3. Сервис Celery Beat
Создайте `/etc/systemd/system/church-cms-celery-beat.service`:
``` ini
[Unit]
Description=The Church CMS Celery Beat Scheduler
After=network.target postgresql.service redis.service

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/var/www/project
Environment=PATH=/var/www/project/venv/bin
ExecStart=/var/www/project/venv/bin/celery -A celery_app beat --loglevel=info
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
#### Активация сервисов
``` bash
# Перезагрузка systemd
sudo systemctl daemon-reload

# Включение автозапуска
sudo systemctl enable church-cms
sudo systemctl enable church-cms-celery
sudo systemctl enable church-cms-celery-beat

# Запуск сервисов
sudo systemctl start church-cms
sudo systemctl start church-cms-celery
sudo systemctl start church-cms-celery-beat
```


### Паспорта, источники и связи (PR #21)

Перед запуском обновлённого приложения примените миграцию в окружении проекта:

```bash
alembic upgrade head
python -m unittest discover -s tests -p 'test_research_completion.py'
```

Миграция `f4b9c2d7a103` добавляет таблицы паспортов, источников и связей.
Без неё запросы страниц статей обращаются к отсутствующим таблицам.
Существующие статьи не требуют заполнения паспорта. Заполненные сведения,
источники и исходящие связи с опубликованными статьями отображаются под текстом.
Обратные связи автоматически не создаются. Лимит — 50 строк источников
и 50 строк связей на статью; превышение возвращает ошибку.
При ошибке формы текстовые данные восстанавливаются; файл превью необходимо
выбрать заново (ограничение браузера).
